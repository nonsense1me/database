import pytest

from helpers import TEST_PASSWORD, book, csrf_token, scalar


def select_role(browser, role, username):
    path = f"/login/{role}"
    assert browser.get(path).status_code == 200
    return browser.post(path, data={
        "csrf_token": csrf_token(browser), "username": username, "password": TEST_PASSWORD,
    })


def open_patient_account(registrar, patient_id, username):
    path = f"/patients/{patient_id}/account"
    assert registrar.get(path).status_code == 200
    return registrar.post(path, data={
        "csrf_token": csrf_token(registrar), "username": username, "password": TEST_PASSWORD,
        "password_confirmation": TEST_PASSWORD,
    })


def test_anonymous_home_offers_all_four_roles(app):
    browser = app.test_client()
    home = browser.get("/")
    assert home.status_code == 200 and "选择身份" in home.text
    for role in ("patient", "registrar", "doctor", "admin"):
        assert f'href="/login/{role}"' in home.text
    assert browser.get("/login/unknown").status_code == 404
    assert browser.get("/patient/registrations").location == "/login"


@pytest.mark.parametrize(("role", "destination"), [
    ("admin", "/schedules"), ("doctor", "/records"), ("registrar", "/booking"),
])
def test_staff_enters_own_workbench_and_switches_at_home(app, role, destination):
    browser = app.test_client()
    wrong_role = "admin" if role != "admin" else "patient"
    assert select_role(browser, wrong_role, role).status_code == 401
    assert browser.get(destination).location == "/login"
    assert select_role(browser, role, role).location == destination
    assert browser.get(destination).status_code == 200
    logout = browser.post("/logout", data={"csrf_token": csrf_token(browser)})
    assert logout.status_code == 303 and logout.location == "/"
    assert browser.get(destination).location == "/login"


def test_patient_self_booking_is_bound_to_own_account(app, client, doctor_client, seed):
    opened = open_patient_account(client, 1, "patient-one")
    assert opened.status_code == 303
    stored = scalar(seed, "SELECT password_hash FROM sys_accounts WHERE patient_id = 1")
    assert stored and stored != TEST_PASSWORD

    browser = app.test_client()
    assert select_role(browser, "registrar", "patient-one").status_code == 401
    assert select_role(browser, "patient", "patient-one").location == "/patient/booking"
    page = browser.get("/patient/booking?schedule=1")
    assert page.status_code == 200 and "测试患者甲" in page.text
    assert "测试患者乙" not in page.text and 'name="patient_id"' not in page.text
    assert "新增患者" not in page.text and 'href="/booking"' not in page.text
    assert browser.get("/patients").status_code == browser.get("/booking").status_code == 403
    assert browser.get("/records").status_code == browser.get("/schedules").status_code == 403

    data = {"csrf_token": csrf_token(browser), "schedule": 1}
    forged = browser.post("/registrations", data={**data, "patient_id": 2})
    assert forged.status_code == 403
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id = 1") == 3
    booked = browser.post("/registrations", data=data)
    assert booked.status_code == 303 and booked.location == "/patient/registrations"
    own = scalar(seed, "SELECT id FROM registrations WHERE patient_id = 1")
    other = book(seed, patient_id=2)
    pending = browser.get("/patient/registrations")
    assert "测试患者甲" in pending.text and "测试患者乙" not in pending.text
    assert browser.get(f"/patient/registrations/{own}/record").status_code == 404

    for registration in (own, other):
        path = f"/registrations/{registration}/record"
        assert doctor_client.get(path).status_code == 200
        assert doctor_client.post(path, data={
            "csrf_token": csrf_token(doctor_client), "diagnosis": f"诊断 {registration}", "prescription": "模拟处方",
        }).status_code == 303

    assert "查看病历" in browser.get("/patient/registrations?status=completed").text
    assert "模拟处方" in browser.get(f"/patient/registrations/{own}/record").text
    assert browser.get(f"/patient/registrations/{other}/record").status_code == 404
    assert browser.get(f"/registrations/{own}/record").status_code == 403


def test_only_registrar_can_link_patient_and_bound_archive_is_protected(client, admin_client, seed):
    assert admin_client.get("/patients/3/account").status_code == 403
    assert client.post("/patients/3/account").status_code == 403
    assert open_patient_account(client, 3, "patient-three").status_code == 303
    assert client.get("/patients/3/account").status_code == 409
    assert open_patient_account(client, 2, "patient-three").status_code == 409
    assert client.post("/patients/3/delete", data={"csrf_token": csrf_token(client)}).status_code == 409
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE id = 3") == 1
