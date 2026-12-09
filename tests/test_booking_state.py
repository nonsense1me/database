"""六态状态机、停诊、签到与未到诊结算的回归用例（Z3–Z5）。"""
from datetime import datetime, time, timedelta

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
    with app.app_context():
        db.create_registration(1, 1)
        with pytest.raises(db.BookingLimitExceeded) as error:
            db.create_registration(1, 3)  # 同一天（相对日期相同）同科室
    assert error.value.code in {"LIMIT_DAY_DEPT", "LIMIT_SLOT"}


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
