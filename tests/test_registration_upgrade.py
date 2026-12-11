from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest

from helpers import TEST_PASSWORD, book, csrf_token, execute, record_url, row, scalar, use_account


def test_double_cancellation_restores_once_and_preserves_fee(app, client, admin_client, seed):
    page = client.get("/booking?schedule=1")
    assert "¥25.00" in page.text
    form = {"csrf_token": csrf_token(client), "schedule": 1, "patient_id": 1}
    assert client.post("/registrations", data=form).status_code == 303
    appointment = scalar(seed, "SELECT MAX(id) FROM registrations")
    execute(seed, "UPDATE doctors SET registration_fee = 60 WHERE id = 1")
    barrier = Barrier(2)

    def cancel():
        worker = use_account(app.test_client(), "registrar")
        assert "¥25.00" in worker.get("/registrations").text
        barrier.wait(timeout=10)
        return worker.post(
            f"/registrations/{appointment}/cancel",
            data={"csrf_token": csrf_token(worker), "reason": "窗口代退（并发用例）"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(cancel) for _ in range(2)]
        assert sorted(attempt.result(timeout=20) for attempt in attempts) == [303, 409]
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 3
    assert row(seed, "SELECT status, actual_fee FROM registrations WHERE id = %s", (appointment,)) == {
        "status": "cancelled", "actual_fee": Decimal("25.00"),
    }
    assert client.post("/registrations", data=form).status_code == 303
    assert scalar(seed, "SELECT actual_fee FROM registrations WHERE status = 'booked'") == Decimal("60.00")
    rebooked = scalar(seed, "SELECT id FROM registrations WHERE status = 'booked'")
    assert client.post(
        f"/registrations/{rebooked}/cancel",
        data={"csrf_token": csrf_token(client), "reason": "改期"},
    ).status_code == 303

    admin_client.get("/schedules/1/edit")
    assert admin_client.post("/schedules/1/edit", data={
        "csrf_token": csrf_token(admin_client), "doctor_id": 3, "visit_date": "2030-02-01", "time_slot": "PM",
    }).status_code == 303
    cancelled = client.get("/registrations?status=cancelled").text
    assert "陈宁" in cancelled and "林川" not in cancelled
    assert "全天" in cancelled and "2030-02-01" not in cancelled


@pytest.mark.parametrize("status", ["booked", "completed"])
def test_cancellation_rejects_recorded_visits(client, doctor_client, seed, status):
    appointment = book(seed)
    doctor_client.get(record_url(appointment))
    data = {"csrf_token": csrf_token(doctor_client), "diagnosis": "测试诊断", "prescription": "测试处方"}
    assert doctor_client.post(record_url(appointment), data=data).status_code == 303
    assert scalar(seed, "SELECT doctor_id FROM medical_records WHERE registration_id = %s", (appointment,)) == 1
    execute(seed, "UPDATE registrations SET status = %s WHERE id = %s", (status, appointment))
    assert "退号</button>" not in client.get("/registrations").text
    assert client.post(
        f"/registrations/{appointment}/cancel", data={"csrf_token": csrf_token(client)},
    ).status_code == 409
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 3


def test_cancellation_racing_with_consultation_has_one_winner(client, doctor_client, seed):
    client.get("/booking?schedule=1")
    assert client.post("/registrations", data={
        "csrf_token": csrf_token(client), "schedule": 1, "patient_id": 1,
    }).status_code == 303
    appointment = scalar(seed, "SELECT MAX(id) FROM registrations")
    doctor_client.get(record_url(appointment))
    cancel_form = {"csrf_token": csrf_token(client)}
    record_form = {"csrf_token": csrf_token(doctor_client), "diagnosis": "测试诊断", "prescription": "测试处方"}
    barrier = Barrier(2)

    def submit(browser, path, form):
        barrier.wait(timeout=10)
        return browser.post(path, data=form).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancellation = pool.submit(submit, client, f"/registrations/{appointment}/cancel", cancel_form)
        consultation = pool.submit(submit, doctor_client, record_url(appointment), record_form)
        cancelled, recorded = cancellation.result(timeout=20), consultation.result(timeout=20)

    assert sorted((cancelled, recorded)) == [303, 409]
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == (3 if cancelled == 303 else 2)
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (appointment,)) == (
        "cancelled" if cancelled == 303 else "completed"
    )
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s", (appointment,)) == int(recorded == 303)


def test_login_access_and_doctor_visibility(app, client, admin_client, seed):
    appointment = book(seed)
    browser = app.test_client()
    assert browser.get("/staff").location.endswith("/login")
    assert browser.get("/registrations").location.endswith("/login")
    assert browser.get("/login").status_code == 200
    token = csrf_token(browser)
    credentials = {"username": "doctor2", "csrf_token": token}
    assert browser.post("/login", data={**credentials, "password": "wrong"}).status_code == 401
    login = browser.post("/login", data={**credentials, "password": TEST_PASSWORD})
    assert login.status_code == 303 and login.location.endswith("/records")
    assert browser.get(record_url(appointment)).status_code == 404
    assert browser.post(record_url(appointment), data={
        "csrf_token": csrf_token(browser), "diagnosis": "测试诊断", "prescription": "测试处方",
    }).status_code == 404
    assert "测试患者甲" not in browser.get("/records").text
    assert browser.get("/schedules").status_code == 403
    assert client.get(record_url(appointment)).status_code == 403
    assert admin_client.get("/patients").status_code == 403
    assert browser.post("/logout", data={"csrf_token": csrf_token(browser)}).status_code == 303
    assert browser.get("/records").location.endswith("/login")


def test_non_doctors_and_residents_are_rejected_by_schedule_post(admin_client, seed):
    execute(seed, "UPDATE staff SET employment_type = 'resident' WHERE id = 2")
    staff = admin_client.get("/staff?department=1&category=doctor&status=active")
    assert "周晴" in staff.text and "规培生" in staff.text
    admin_client.get("/schedules")
    form = {"csrf_token": csrf_token(admin_client), "visit_date": "2030-02-01", "time_slot": "AM", "remaining_slots": 1}
    for doctor_id in (2, 11):
        assert admin_client.post("/schedules", data={**form, "doctor_id": doctor_id}).status_code == 400
    assert admin_client.post("/schedules", data={**form, "doctor_id": 1}).status_code == 303
    assert admin_client.post("/schedules", data={**form, "doctor_id": 1, "time_slot": "PM"}).status_code == 303
    assert admin_client.post("/schedules", data={**form, "doctor_id": 1}).status_code == 409


def test_staff_transfer_preserves_the_scheduled_department(admin_client, doctor_client, client, seed):
    appointment = book(seed)
    admin_client.get("/staff/1/edit")
    response = admin_client.post("/staff/1/edit", data={
        "csrf_token": csrf_token(admin_client), "staff_no": "D001", "name": "陈宁", "title": "主任医师",
        "department_id": 2, "staff_category": "doctor", "employment_type": "contract",
        "status": "active", "registration_fee": "25.00", "can_schedule": "1",
    })
    assert response.status_code == 303
    assert scalar(seed, "SELECT department_id FROM staff WHERE id = 1") == 2
    assert scalar(seed, "SELECT department_id FROM schedules WHERE id = 1") == 1
    assert "全科医学科" in doctor_client.get(record_url(appointment)).text
    booking = client.get("/booking?schedule=1")
    assert 'name="schedule" value="1"' not in booking.text
    assert client.post("/registrations", data={
        "csrf_token": csrf_token(client), "schedule": 1, "patient_id": 2,
    }).status_code == 409
