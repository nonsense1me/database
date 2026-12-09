import pytest

from helpers import add_record, book, csrf_token, row, scalar


def test_edit_patient_name_preserves_identity_and_registration(client, seed):
    registration_id = book(seed, patient_id=1, status="completed")
    record_id = add_record(seed, registration_id)
    edit_url = "/patients/1/edit"

    page = client.get(edit_url)
    assert page.status_code == 200
    assert "**************0001" in page.text
    assert "DEMO00000000000001" not in page.text

    result = client.post(
        edit_url,
        data={"csrf_token": csrf_token(client), "name": " 测试患者甲新姓名 ", "identity_number": ""},
        follow_redirects=True,
    )
    assert result.history[0].status_code == 303
    assert "测试患者甲新姓名" in result.text
    assert row(seed, "SELECT name, identity_number FROM patients WHERE id = 1") == {
        "name": "测试患者甲新姓名",
        "identity_number": "DEMO00000000000001",
    }
    assert scalar(seed, "SELECT patient_id FROM registrations WHERE id = %s", (registration_id,)) == 1
    assert scalar(seed, "SELECT registration_id FROM medical_records WHERE id = %s", (record_id,)) == registration_id


def test_edit_patient_identity_and_resubmit_same_values(client, seed):
    edit_url = "/patients/1/edit"
    client.get(edit_url)
    form = {"csrf_token": csrf_token(client), "name": "测试患者甲", "identity_number": "demo00000000000004"}

    assert client.post(edit_url, data=form).status_code == 303
    assert client.post(edit_url, data=form).status_code == 303
    page = client.get(edit_url)

    assert scalar(seed, "SELECT identity_number FROM patients WHERE id = 1") == "DEMO00000000000004"
    assert "**************0004" in page.text
    assert "DEMO00000000000004" not in page.text


def test_edit_duplicate_identity_keeps_patient_unchanged(client, seed):
    edit_url = "/patients/1/edit"
    client.get(edit_url)
    response = client.post(
        edit_url,
        data={"csrf_token": csrf_token(client), "name": "另一个名字", "identity_number": "DEMO00000000000002"},
    )

    assert response.status_code == 409
    assert "该证件号已登记" in response.text
    assert "DEMO00000000000002" not in response.text
    assert row(seed, "SELECT name, identity_number FROM patients WHERE id = 1") == {
        "name": "测试患者甲",
        "identity_number": "DEMO00000000000001",
    }


@pytest.mark.parametrize(
    ("name", "identity_number"),
    [(" ", ""), ("测" * 61, ""), ("新姓名", "not-an-identity-number")],
)
def test_edit_invalid_fields_keeps_patient_unchanged(client, seed, name, identity_number):
    edit_url = "/patients/1/edit"
    client.get(edit_url)
    response = client.post(
        edit_url,
        data={"csrf_token": csrf_token(client), "name": name, "identity_number": identity_number},
    )

    assert response.status_code == 400
    assert scalar(seed, "SELECT name FROM patients WHERE id = 1") == "测试患者甲"


def test_delete_unbooked_patient_removes_directory_and_booking_option(client, seed):
    assert 'href="/patients/3/edit"' in client.get("/patients").text
    assert 'action="/patients/3/delete"' in client.get("/patients/3/edit").text
    assert "测试患者丙" in client.get("/booking?schedule=1").text

    token = {"csrf_token": csrf_token(client)}
    deleted = client.post("/patients/3/delete", data=token, follow_redirects=True)

    assert deleted.history[0].status_code == 303
    assert "患者已删除" in deleted.text
    assert "测试患者丙" not in deleted.text
    assert "测试患者丙" not in client.get("/booking?schedule=1").text
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE id = 3") == 0
    assert client.post("/patients/3/delete", data=token).status_code == 404
    assert client.get("/patients/3/edit").status_code == 404


@pytest.mark.parametrize("status", ["booked", "completed"])
def test_delete_refuses_patient_booked_after_form_opened(client, seed, status):
    edit_url = "/patients/1/edit"
    delete_url = "/patients/1/delete"
    assert f'action="{delete_url}"' in client.get(edit_url).text
    token = {"csrf_token": csrf_token(client)}
    registration_id = book(seed, patient_id=1, status=status)

    current = client.get(edit_url)
    response = client.post(delete_url, data=token)

    assert "已有挂号记录" in current.text
    assert f'action="{delete_url}"' not in current.text
    assert response.status_code == 409
    assert "该患者已有挂号记录" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE id = 1") == 1
    assert scalar(seed, "SELECT patient_id FROM registrations WHERE id = %s", (registration_id,)) == 1


def test_edit_and_delete_reject_requests_without_csrf(client, seed):
    edit = client.post("/patients/1/edit", data={"name": "新姓名"})
    delete = client.post("/patients/1/delete")

    assert edit.status_code == 403
    assert delete.status_code == 403
    assert client.get("/patients/1/delete").status_code == 405
    assert scalar(seed, "SELECT name FROM patients WHERE id = 1") == "测试患者甲"
