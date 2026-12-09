from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import pytest

from helpers import book, csrf_token, execute, row, scalar
from hospital import db


def next_unused_date(conn):
    latest = scalar(conn, "SELECT MAX(visit_date) FROM schedules")
    return (latest + timedelta(days=1)).isoformat()


def test_schedule_fields_for_registration_module(app, seed):
    with app.app_context():
        slots = db.list_schedules(department_id=1, doctor_id=1)
    assert [slot["schedule_id"] for slot in slots] == [1, 2]
    assert slots[0] == {
        "id": 1, "schedule_id": 1, "doctor_id": 1, "doctor_name": "陈宁",
        "title": "主任医师", "department_id": 1, "department_name": "全科医学科",
        "visit_date": scalar(seed, "SELECT visit_date FROM schedules WHERE id = 1"),
        "remaining_slots": 3,
    }


def test_create_schedule_only_appears_in_matching_search_and_booking(client, seed):
    visit_date = next_unused_date(seed)
    assert 'href="/schedules"' in client.get("/").text
    client.get("/schedules")
    saved = client.post(
        "/schedules",
        data={"csrf_token": csrf_token(client), "doctor_id": 3, "visit_date": visit_date, "remaining_slots": 5},
        follow_redirects=True,
    )
    assert saved.status_code == 200 and saved.history[0].status_code == 303
    assert "排班已新增" in saved.text
    schedule = row(seed, "SELECT id, remaining_slots FROM schedules WHERE doctor_id = 3 AND visit_date = %s", (visit_date,))
    assert schedule["remaining_slots"] == 5
    edit_link = f'href="/schedules/{schedule["id"]}/edit"'
    assert edit_link in saved.text
    assert edit_link not in client.get("/schedules", query_string={"doctor": 1, "date": visit_date}).text
    assert edit_link not in client.get("/schedules", query_string={"doctor": 3, "date": "2020-01-01"}).text

    booking = client.get("/", query_string={"doctor": 3, "schedule": schedule["id"]})
    assert f'name="schedule" value="{schedule["id"]}"' in booking.text
    assert "余 5 号" in booking.text


def test_historical_schedule_is_searchable_in_directory(client, seed):
    execute(seed, "UPDATE schedules SET visit_date = %s WHERE id = 1", ("2020-01-02",))
    search = client.get("/schedules", query_string={"date": "2020-01-02"})
    booking = client.get("/", query_string={"schedule": 1})

    assert 'href="/schedules/1/edit"' in search.text
    assert 'name="schedule" value="1"' not in booking.text
    assert client.get("/schedules?date=2026-02-30").status_code == 400


@pytest.mark.parametrize(
    ("field", "value"),
    [("doctor_id", "999999"), ("visit_date", "2026-02-30"), ("remaining_slots", "-1"), ("remaining_slots", "2147483648")],
)
def test_create_invalid_schedule_does_not_insert(client, seed, field, value):
    client.get("/schedules")
    form = {"csrf_token": csrf_token(client), "doctor_id": 1, "visit_date": next_unused_date(seed), "remaining_slots": 0}
    response = client.post("/schedules", data={**form, field: value})

    assert response.status_code == 400
    assert scalar(seed, "SELECT COUNT(*) FROM schedules") == 5


def test_same_doctor_same_day_is_rejected_on_create_and_edit(client, seed):
    client.get("/schedules")
    existing_date = scalar(seed, "SELECT visit_date FROM schedules WHERE id = 1")
    form = {"csrf_token": csrf_token(client), "doctor_id": 1, "visit_date": existing_date.isoformat()}
    created = client.post("/schedules", data={**form, "remaining_slots": 8})
    edited = client.post("/schedules/2/edit", data=form)

    assert created.status_code == edited.status_code == 409
    assert "该医生在这一天已有排班" in created.text
    assert "该医生在这一天已有排班" in edited.text
    assert scalar(seed, "SELECT COUNT(*) FROM schedules") == 5
    assert scalar(seed, "SELECT visit_date FROM schedules WHERE id = 2") != existing_date


def test_edit_schedule_with_registration_is_locked(client, seed):
    appointment = book(seed, schedule_id=1)
    original = row(seed, "SELECT doctor_id, visit_date, remaining_slots FROM schedules WHERE id = 1")
    page = client.get("/schedules/1/edit")
    assert "医生和出诊日期已锁定" in page.text
    visit_date = next_unused_date(seed)

    # 换医生会被拒绝
    assert client.post(
        "/schedules/1/edit",
        data={
            "csrf_token": csrf_token(client),
            "doctor_id": 3,
            "visit_date": original["visit_date"].isoformat(),
        },
    ).status_code == 409
    # 换出诊日期同样会被拒绝
    assert client.post(
        "/schedules/1/edit",
        data={"csrf_token": csrf_token(client), "doctor_id": 1, "visit_date": visit_date},
    ).status_code == 409
    # 不改这两项时仍可保存（幂等）
    assert client.post(
        "/schedules/1/edit",
        data={
            "csrf_token": csrf_token(client),
            "doctor_id": 1,
            "visit_date": original["visit_date"].isoformat(),
        },
    ).status_code == 303

    assert row(seed, "SELECT doctor_id, visit_date, remaining_slots FROM schedules WHERE id = 1") == original
    assert scalar(seed, "SELECT schedule_id FROM registrations WHERE id = %s", (appointment,)) == 1


def test_edit_schedule_without_registration_changes_doctor_and_date(client, seed):
    visit_date = next_unused_date(seed)
    client.get("/schedules/2/edit")
    form = {"csrf_token": csrf_token(client), "doctor_id": 4, "visit_date": visit_date}

    assert client.post("/schedules/2/edit", data=form).status_code == 303
    assert row(seed, "SELECT doctor_id, visit_date FROM schedules WHERE id = 2") == {
        "doctor_id": 4,
        "visit_date": date.fromisoformat(visit_date),
    }


def test_adjust_slots_uses_deltas_and_rejects_negative_or_overflow_result(client, seed):
    client.get("/schedules/1/edit")
    form = {"csrf_token": csrf_token(client)}
    path = "/schedules/1/slots"

    assert client.post(path, data={**form, "slot_delta": 3}).status_code == 303
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 6
    assert client.post(path, data={**form, "slot_delta": -6}).status_code == 303
    assert client.post(path, data={**form, "slot_delta": -1}).status_code == 409
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 0

    assert client.post(path, data={**form, "slot_delta": 2_147_483_647}).status_code == 303
    assert client.post(path, data={**form, "slot_delta": 1}).status_code == 409
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 2_147_483_647
    assert client.post(path, data={**form, "slot_delta": 0}).status_code == 400


def test_schedule_writes_need_csrf_and_missing_schedule_returns_404(client, seed):
    for path in ("/schedules", "/schedules/1/edit", "/schedules/1/slots"):
        assert client.post(path).status_code == 403
    assert client.get("/schedules/999999/edit").status_code == 404
    form = {"csrf_token": csrf_token(client)}
    assert client.post("/schedules/999999/slots", data={**form, "slot_delta": 1}).status_code == 404
    assert scalar(seed, "SELECT COUNT(*) FROM schedules") == 5


@pytest.mark.parametrize(("delta", "final_slots"), [(2, 2), (-1, 0)])
def test_concurrent_adjustment_and_booking_keep_correct_quota(app, seed, delta, final_slots):
    barrier = Barrier(2)

    def submit(path, fields):
        with app.test_client() as client:
            assert client.get("/schedules/2/edit").status_code == 200
            token = csrf_token(client)
            barrier.wait(timeout=10)
            return client.post(path, data={**fields, "csrf_token": token}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        booking = pool.submit(submit, "/registrations", {"schedule": 2, "patient_id": 1})
        adjustment = pool.submit(submit, "/schedules/2/slots", {"slot_delta": delta})
        booking_status, adjustment_status = booking.result(timeout=20), adjustment.result(timeout=20)

    assert sorted([booking_status, adjustment_status]) == [303, 303 if delta > 0 else 409]
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 2") == final_slots
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE schedule_id = 2") == int(booking_status == 303)


def test_two_patients_racing_for_last_slot_cannot_oversell(app, seed):
    barrier = Barrier(2)

    def submit(patient_id):
        with app.test_client() as client:
            assert client.get("/?schedule=2").status_code == 200
            token = csrf_token(client)
            barrier.wait(timeout=10)
            return client.post(
                "/registrations",
                data={"csrf_token": token, "schedule": 2, "patient_id": patient_id},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, 1)
        second = pool.submit(submit, 2)
        assert sorted([first.result(timeout=20), second.result(timeout=20)]) == [303, 409]

    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 2") == 0
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE schedule_id = 2") == 1


@pytest.mark.parametrize(("patient_id", "status"), [(1, 409), (999999, 400)])
def test_booking_insert_failure_rolls_back_slot_decrement(client, seed, patient_id, status):
    assert client.get("/?schedule=1").status_code == 200
    form = {"csrf_token": csrf_token(client), "schedule": 1}
    assert client.post("/registrations", data={**form, "patient_id": 1}).status_code == 303
    assert client.post("/registrations", data={**form, "patient_id": patient_id}).status_code == status

    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 2
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE schedule_id = 1") == 1
