from concurrent.futures import ThreadPoolExecutor
from threading import Event

from helpers import TEST_PASSWORD_HASH, csrf_token, execute, scalar, use_account
from hospital import db


def patient_session(app, seed):
    with seed.cursor() as cursor:
        cursor.execute(
            "INSERT INTO sys_accounts (patient_id, username, password_hash, role) VALUES (1, %s, %s, 'patient')",
            ("booking-limit-patient", TEST_PASSWORD_HASH),
        )
        account_id = cursor.lastrowid
    browser = app.test_client()
    with browser.session_transaction() as session:
        session["account_id"] = account_id
    return browser


def book(browser, schedule_id, *, is_window=False):
    page = "/booking" if is_window else "/patient/booking"
    assert browser.get(f"{page}?schedule={schedule_id}").status_code == 200
    form = {"csrf_token": csrf_token(browser), "schedule": schedule_id}
    if is_window:
        form["patient_id"] = 1
    return browser.post("/registrations", data=form)


def test_refund_cooldown_blocks_online_booking_but_allows_counter(app, client, seed):
    for motive in ("user", "counter", "user"):
        execute(
            seed,
            """
            INSERT INTO registrations (schedule_id, patient_id, status, cancelled_by_reason)
            VALUES (1, 1, 'cancelled', %s)
            """,
            (motive,),
        )
    online = book(patient_session(app, seed), 1)
    assert online.status_code == 429 and "请到医院窗口办理" in online.text
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 3

    assert book(client, 1, is_window=True).status_code == 303
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 2


def test_cooldown_uses_cancellation_time_and_excludes_suspended_bookings(app, seed):
    browser = patient_session(app, seed)
    for reason in ("user", "counter", "suspended"):
        execute(
            seed,
            """
            INSERT INTO registrations (schedule_id, patient_id, status, cancelled_by_reason, registered_at)
            VALUES (1, 1, 'cancelled', %s, NOW() - INTERVAL 10 DAY)
            """,
            (reason,),
        )
    assert book(browser, 1).status_code == 303
    execute(
        seed,
        """
        INSERT INTO registrations (schedule_id, patient_id, status, cancelled_by_reason, registered_at)
        VALUES (1, 1, 'cancelled', 'user', NOW() - INTERVAL 10 DAY)
        """,
    )
    blocked = book(browser, 2)
    assert blocked.status_code == 429 and "已退号 3 次" in blocked.text
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 2") == 1


def test_no_show_freeze_only_blocks_online_booking_until_expiry(app, client, seed):
    browser = patient_session(app, seed)
    for _ in range(2):
        execute(
            seed,
            "INSERT INTO registrations (schedule_id, patient_id, status, no_show_at) VALUES (1, 1, 'no_show', NOW())",
        )
    blocked = book(browser, 1)
    assert blocked.status_code == 429 and "线上预约已冻结" in blocked.text
    assert book(client, 1, is_window=True).status_code == 303

    execute(seed, "UPDATE registrations SET no_show_at = NOW() - INTERVAL 8 DAY WHERE status = 'no_show'")
    assert book(browser, 2).status_code == 303


def test_concurrent_same_day_department_limit_blocks_second_schedule(app, seed, monkeypatch):
    original_limits = db.enforce_booking_limits
    original_eligibility = db.eligible_doctor
    first_policy_checked = Event()
    second_doctor_checked = Event()

    def wait_after_first_limit_check(cursor, patient_id, schedule, now, **kwargs):
        original_limits(cursor, patient_id, schedule, now, **kwargs)
        if schedule["id"] == 2:
            first_policy_checked.set()
            assert second_doctor_checked.wait(timeout=10)

    def observe_eligibility(cursor, doctor_id, department_id, **kwargs):
        doctor = original_eligibility(cursor, doctor_id, department_id, **kwargs)
        if doctor_id == 2:
            second_doctor_checked.set()
        return doctor

    monkeypatch.setattr(db, "enforce_booking_limits", wait_after_first_limit_check)
    monkeypatch.setattr(db, "eligible_doctor", observe_eligibility)

    def book_at_window(schedule_id):
        return book(use_account(app.test_client(), "registrar"), schedule_id, is_window=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(book_at_window, 2)
        assert first_policy_checked.wait(timeout=10)
        second = pool.submit(book_at_window, 3)
        assert first.result(timeout=20).status_code == 303
        rejected = second.result(timeout=20)

    assert rejected.status_code == 429 and "同一天在同一科室只能预约" in rejected.text
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE patient_id = 1") == 1
    assert scalar(seed, "SELECT SUM(remaining_slots) FROM schedules WHERE id IN (2, 3)") == 4
