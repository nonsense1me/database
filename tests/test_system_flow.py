"""System tests across the booking and medical record flow (TC-SYS-*)."""
from helpers import book, csrf_token, record_url, scalar, use_account


def book_through_ui(client, seed, schedule_id=1, patient_id=1):
    """Book a schedule through the real form and return the new registration id."""
    client.get("/booking")
    response = client.post(
        "/registrations",
        data={
            "csrf_token": csrf_token(client),
            "patient_id": patient_id,
            "schedule": schedule_id,
        },
    )
    assert response.status_code == 303
    return scalar(seed, "SELECT MAX(id) FROM registrations")


def test_end_to_end_booking_then_record(client, seed):
    """TC-SYS-01: filter, book, write the record and read it back."""
    registration_id = book_through_ui(client, seed)
    use_account(client, "doctor")

    page = client.get(record_url(registration_id))
    assert page.status_code == 200
    assert "保存病历" in page.text

    response = client.post(
        record_url(registration_id),
        data={
            "csrf_token": csrf_token(client),
            "diagnosis": "急性支气管炎",
            "prescription": "阿莫西林 0.5g 每日三次，共 5 天",
        },
    )
    assert response.status_code == 303

    page = client.get(record_url(registration_id))
    assert "病历录入成功" in page.text
    assert "急性支气管炎" in page.text
    assert "阿莫西林 0.5g 每日三次，共 5 天" in page.text
    assert (
        scalar(seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,))
        == "completed"
    )


def test_record_does_not_change_remaining_slots(client, seed):
    """TC-SYS-02: booking spends one slot, writing the record spends none."""
    before = scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1")
    registration_id = book_through_ui(client, seed)
    use_account(client, "doctor")
    after_booking = scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1")
    assert after_booking == before - 1

    client.post(
        record_url(registration_id),
        data={
            "csrf_token": csrf_token(client),
            "diagnosis": "复诊",
            "prescription": "观察",
        },
    )

    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == after_booking


def test_booking_page_regression(client, seed):
    """TC-SYS-03: the existing booking page still loads and filters."""
    page = client.get("/booking")
    assert page.status_code == 200
    assert "出诊排班" in page.text

    filtered = client.get("/booking", query_string={"department": 2})
    assert filtered.status_code == 200
    assert "林川" in filtered.text
    assert "许安" not in filtered.text


def test_navigation_reflects_logged_in_role(client, doctor_client):
    booking = client.get("/booking")
    assert 'href="/registrations"' in booking.text
    assert 'href="/records"' not in booking.text
    assert client.get("/records").status_code == 403

    records = doctor_client.get("/records")
    assert records.status_code == 200
    assert "病历管理" in records.text
    assert 'href="/patients"' not in records.text


def test_pending_record_appears_after_booking(doctor_client, seed):
    """A freshly booked registration is offered to the record module."""
    registration_id = book(seed, patient_id=1, schedule_id=1)

    page = doctor_client.get("/records")

    assert page.status_code == 200
    assert "共 1 条待录入" in page.text
    assert 'href="{}"'.format(record_url(registration_id)) in page.text
