"""六态状态机、停诊、签到与未到诊结算的回归用例（Z3–Z5）。"""
from datetime import date, datetime, time, timedelta

import pytest

from helpers import book, execute, row, scalar
from hospital import db


def schedule_visit(conn, schedule_id):
    return scalar(conn, "SELECT visit_date FROM schedules WHERE id = %s", (schedule_id,))


def seed_booking(app, seed, patient_id=1, schedule_id=1):
    """直接建一条 booked 挂号，避免受放号窗口影响。"""
    with app.app_context():
        registration_id = book(seed, patient_id=patient_id, schedule_id=schedule_id)
        execute(seed, "UPDATE schedules SET remaining_slots = remaining_slots - 1 WHERE id = %s", (schedule_id,))
    return registration_id


def test_check_in_assigns_queue_number_and_is_idempotent(app, seed):
    registration_id = seed_booking(app, seed)
    window = datetime.combine(schedule_visit(seed, 1), time(7, 30))

    with app.app_context():
        first = db.check_in(registration_id, now=window)
        second = db.check_in(registration_id, now=window)

    assert first == {"queue_no": 1, "already_checked_in": False}
    assert second == {"queue_no": 1, "already_checked_in": True}
    assert row(seed, "SELECT status, queue_no FROM registrations WHERE id = %s", (registration_id,)) == {
        "status": "checked_in",
        "queue_no": 1,
    }


def test_check_in_rejected_outside_window(app, seed):
    registration_id = seed_booking(app, seed)
    too_early = datetime.combine(schedule_visit(seed, 1), time(0, 30))

    with app.app_context():
        with pytest.raises(db.CheckinWindowClosed):
            db.check_in(registration_id, now=too_early)
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,)) == "booked"


def test_missed_then_recheck_issues_new_queue_number(app, seed):
    registration_id = seed_booking(app, seed)
    window = datetime.combine(schedule_visit(seed, 1), time(7, 30))

    with app.app_context():
        db.check_in(registration_id, now=window)
        db.mark_missed(registration_id, now=window)
        result = db.recheck(registration_id, now=window)

    assert result == {"queue_no": 2, "status": "checked_in"}
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE id = %s", (registration_id,)) == 1


def test_recheck_requires_missed_state(app, seed):
    registration_id = seed_booking(app, seed)
    window = datetime.combine(schedule_visit(seed, 1), time(7, 30))

    with app.app_context():
        with pytest.raises(db.InvalidTransition) as error:
            db.recheck(registration_id, now=window)
    assert error.value.code == "NOT_MISSED"


def test_suspend_cancels_bookings_without_returning_slots(app, seed):
    registration_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    before = scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1")

    with app.app_context():
        cancelled = db.suspend_schedule(1, reason="医生临时手术")

    assert cancelled == 1
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == before
    assert row(seed, "SELECT status, cancelled_by_reason FROM registrations WHERE id = %s", (registration_id,)) == {
        "status": "cancelled",
        "cancelled_by_reason": "suspended",
    }
    assert scalar(seed, "SELECT status FROM schedules WHERE id = 1") == "suspended"


def test_suspend_blocked_while_patient_in_consultation(app, seed):
    registration_id = seed_booking(app, seed)
    window = datetime.combine(schedule_visit(seed, 1), time(7, 30))

    with app.app_context():
        db.check_in(registration_id, now=window)
        with pytest.raises(db.ScheduleHasConsultation):
            db.suspend_schedule(1, reason="测试")

    assert scalar(seed, "SELECT status FROM schedules WHERE id = 1") == "open"


def test_settle_no_show_is_idempotent_and_skips_consultation(app, seed):
    booked_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    checked_id = seed_booking(app, seed, patient_id=2, schedule_id=1)
    window = datetime.combine(schedule_visit(seed, 1), time(7, 30))

    with app.app_context():
        db.check_in(checked_id, now=window)
        future = datetime.now() + timedelta(days=5)
        first = db.settle_no_show(future)
        second = db.settle_no_show(future)

    assert first >= 1
    assert second == 0
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (booked_id,)) == "no_show"
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (checked_id,)) == "checked_in"


def test_same_day_same_department_limit(app, seed):
    visit = schedule_visit(seed, 1)  # 与排班 1 同一天
    with app.app_context():
        other = db.create_schedule(2, visit, 3, "AM")  # 同一科室（全科医学科）的另一位医生
        db.create_registration(1, 1)
        with pytest.raises(db.BookingLimitExceeded) as error:
            db.create_registration(1, other)
    assert error.value.code == "LIMIT_DAY_DEPT"


def test_unverified_patient_limited_to_one_active_booking(app, seed):
    execute(seed, "UPDATE patients SET verification_status = 'online_unverified' WHERE id = 2")

    with app.app_context():
        db.create_registration(2, 1)
        with pytest.raises(db.BookingLimitExceeded) as error:
            db.create_registration(2, 3)
    assert error.value.code == "LIMIT_UNVERIFIED"


def test_booking_window_rejects_far_future_schedule(app, seed):
    far = datetime.now().date() + timedelta(days=db.BOOK_AHEAD_DAYS + 3)
    with app.app_context():
        schedule_id = db.create_schedule(1, far, 3, "AM")
        with pytest.raises(db.BookingWindowClosed):
            db.create_registration(1, schedule_id)
def test_counter_cancel_requires_reason(app, seed):
    registration_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    with app.app_context():
        with pytest.raises(db.InvalidTransition) as error:
            db.cancel_registration(registration_id, channel="counter")
    assert error.value.code == "REASON_REQUIRED"
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,)) == "booked"


def test_counter_cancel_with_reason_returns_slot(app, seed):
    registration_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    before = scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1")
    with app.app_context():
        db.cancel_registration(registration_id, channel="counter", reason="患者临时有事")
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == before + 1
    assert row(seed, "SELECT status, cancelled_by_reason, cancel_reason FROM registrations WHERE id = %s",
               (registration_id,)) == {
        "status": "cancelled", "cancelled_by_reason": "counter", "cancel_reason": "患者临时有事",
    }


def test_online_cancel_blocked_for_same_day(app, seed):
    with app.app_context():
        schedule_id = db.create_schedule(1, date.today(), 3, "PM")
        registration_id = book(seed, patient_id=2, schedule_id=schedule_id)
        with pytest.raises(db.InvalidTransition) as error:
            db.cancel_registration(
                registration_id, channel="online", patient_id=2,
                now=datetime.combine(date.today(), time(9, 0)),
            )
    assert error.value.code == "SAME_DAY_ONLINE"


def test_online_cancel_blocked_inside_deadline(app, seed):
    visit = schedule_visit(seed, 1)
    registration_id = seed_booking(app, seed, patient_id=3, schedule_id=1)
    with app.app_context():
        with pytest.raises(db.InvalidTransition) as error:
            db.cancel_registration(
                registration_id, channel="online", patient_id=3,
                now=datetime.combine(visit, time(7, 30)),
            )
    assert error.value.code == "REFUND_DEADLINE_PASSED"


def test_cancel_rejects_other_patients_registration(app, seed):
    registration_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    with app.app_context():
        with pytest.raises(db.InvalidTransition) as error:
            db.cancel_registration(registration_id, channel="online", patient_id=2)
    assert error.value.code == "NOT_OWNER"


def test_suspended_schedule_cannot_be_booked(app, seed):
    with app.app_context():
        db.suspend_schedule(1, reason="停诊测试")
        with pytest.raises(db.InvalidTransition) as error:
            db.create_registration(1, 1)
    assert error.value.code == "SCHEDULE_SUSPENDED"


def test_missed_rejects_other_doctors_schedule(app, seed):
    registration_id = seed_booking(app, seed, patient_id=1, schedule_id=1)
    with app.app_context():
        db.check_in(registration_id, now=datetime.combine(schedule_visit(seed, 1), time(7, 30)))
        with pytest.raises(db.InvalidTransition) as error:
            db.mark_missed(registration_id, doctor_id=2)
    assert error.value.code == "NOT_OWNER"
