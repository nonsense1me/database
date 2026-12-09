from html import unescape
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from helpers import csrf_token, execute, row, scalar


BOOKING_CONTEXT = {"department": 1, "doctor": 2, "schedule": 3}
EXPECTED_QUERY = {key: [str(value)] for key, value in BOOKING_CONTEXT.items()}
NEW_IDENTITY = "DEMO00000000000004"


def new_patient_url(page):
    match = re.search(r'href="(/patients/new\?[^"]+)"', page.text)
    assert match is not None
    return unescape(match.group(1))


def test_add_patient_from_booking_returns_to_same_slot_and_selects_patient(client, seed):
    schedule = BOOKING_CONTEXT["schedule"]
    remaining = scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = %s", (schedule,))
    booking_page = client.get("/booking", query_string=BOOKING_CONTEXT)
    create_url = new_patient_url(booking_page)
    assert parse_qs(urlsplit(create_url).query) == EXPECTED_QUERY

    create_page = client.get(create_url)
    assert create_page.status_code == 200
    for field, value in BOOKING_CONTEXT.items():
        assert f'name="{field}" value="{value}"' in create_page.text

    form = {**BOOKING_CONTEXT, "csrf_token": csrf_token(client)}
    created = client.post("/patients", data={**form, "name": "挂号新患者", "identity_number": NEW_IDENTITY})
    assert created.status_code == 303
    patient_id = scalar(seed, "SELECT id FROM patients WHERE identity_number = %s", (NEW_IDENTITY,))
    returned_url = urlsplit(created.location)
    assert returned_url.path == "/booking" and returned_url.fragment == "booking-heading"
    assert parse_qs(returned_url.query) == {**EXPECTED_QUERY, "patient_id": [str(patient_id)]}

    returned = client.get(created.location)
    assert returned.status_code == 200
    assert f'<option value="{patient_id}" selected>挂号新患者' in returned.text
    assert f'name="schedule" value="{schedule}"' in returned.text
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = %s", (schedule,)) == remaining
    assert scalar(seed, "SELECT COUNT(*) FROM registrations") == 0

    booked = client.post("/registrations", data={**form, "patient_id": patient_id})
    assert booked.status_code == 303
    assert row(seed, "SELECT patient_id, schedule_id FROM registrations") == {
        "patient_id": patient_id,
        "schedule_id": schedule,
    }
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = %s", (schedule,)) == remaining - 1


@pytest.mark.parametrize(
    ("name", "identity_number", "status"),
    [(" ", NEW_IDENTITY, 400), ("重号患者", "DEMO00000000000001", 409)],
)
def test_booking_context_survives_patient_form_errors(client, seed, name, identity_number, status):
    client.get("/patients/new", query_string=BOOKING_CONTEXT)
    form = {**BOOKING_CONTEXT, "csrf_token": csrf_token(client)}
    result = client.post("/patients", data={**form, "name": name, "identity_number": identity_number})

    assert result.status_code == status
    assert "保存并返回挂号" in result.text
    for field, value in BOOKING_CONTEXT.items():
        assert f'name="{field}" value="{value}"' in result.text
    assert scalar(seed, "SELECT COUNT(*) FROM patients") == 3
    assert scalar(seed, "SELECT COUNT(*) FROM registrations") == 0


def test_booking_offers_patient_creation_when_no_existing_patients(client, seed):
    execute(seed, "DELETE FROM patients")
    page = client.get("/booking", query_string={"schedule": 1})
    assert "数据库里还没有可选患者" in page.text
    assert parse_qs(urlsplit(new_patient_url(page)).query) == {"schedule": ["1"]}


def test_add_patient_returns_to_slot_even_if_it_sells_out(client, seed):
    schedule = BOOKING_CONTEXT["schedule"]
    client.get("/patients/new", query_string=BOOKING_CONTEXT)
    execute(seed, "UPDATE schedules SET remaining_slots = 0 WHERE id = %s", (schedule,))
    result = client.post(
        "/patients",
        data={
            **BOOKING_CONTEXT,
            "csrf_token": csrf_token(client),
            "name": "稍后挂号患者",
            "identity_number": NEW_IDENTITY,
        },
        follow_redirects=True,
    )

    assert result.status_code == 200
    assert "患者已新增" in result.text and "这个排班已约满" in result.text
    assert 'name="patient_id"' not in result.text
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE identity_number = %s", (NEW_IDENTITY,)) == 1
    assert scalar(seed, "SELECT COUNT(*) FROM registrations") == 0


def test_patient_directory_creation_returns_to_directory(client, seed):
    client.get("/patients")
    result = client.post(
        "/patients",
        data={"csrf_token": csrf_token(client), "name": "独立新增患者", "identity_number": NEW_IDENTITY},
    )

    assert result.status_code == 303
    redirect = urlsplit(result.location)
    assert redirect.path == "/patients"
    assert parse_qs(redirect.query) == {"q": ["独立新增患者"]}
