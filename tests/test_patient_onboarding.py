from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from helpers import TEST_PASSWORD, csrf_token, row, scalar
from werkzeug.security import check_password_hash


PROFILE = {
    "name": "测试线上患者",
    "identity_number": "DEMO00000000000911",
    "phone_number": "13900000001",
    "username": "online-patient",
    "password": TEST_PASSWORD,
    "password_confirmation": TEST_PASSWORD,
}


def signup(browser, **overrides):
    entry = browser.get("/patient/register")
    assert entry.status_code == 200 and entry.cache_control.no_store
    return browser.post("/patient/register", data={**PROFILE, **overrides, "csrf_token": csrf_token(browser)})


def account(seed):
    return row(
        seed,
        """SELECT a.id, a.patient_id, a.password_hash, a.session_version, p.verification_status, p.phone_number
           FROM sys_accounts AS a JOIN patients AS p ON p.id = a.patient_id
           WHERE a.username = %s""",
        (PROFILE["username"],),
    )


def book(browser, schedule_id):
    assert browser.get(f"/patient/booking?schedule={schedule_id}").status_code == 200
    return browser.post("/registrations", data={"csrf_token": csrf_token(browser), "schedule": schedule_id})


def test_public_signup_creates_linked_account_and_can_log_in(app, seed):
    browser = app.test_client()
    assert 'href="/patient/register"' in browser.get("/").text
    invalid = signup(browser, password_confirmation="different-password")
    assert invalid.status_code == 400 and invalid.cache_control.no_store
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE identity_number=%s", (PROFILE["identity_number"],)) == 0
    assert browser.post("/patient/register", data=PROFILE).status_code == 403
    response = signup(browser)
    assert response.status_code == 303 and response.location == "/login/patient"
    saved = account(seed)
    assert saved["verification_status"] == "online_unverified"
    assert saved["phone_number"] == PROFILE["phone_number"]
    assert saved["password_hash"] != TEST_PASSWORD and check_password_hash(saved["password_hash"], TEST_PASSWORD)

    assert "开户申请已提交" in browser.get(response.location).text
    login = browser.post(response.location, data={
        "username": PROFILE["username"], "password": TEST_PASSWORD, "csrf_token": csrf_token(browser),
    })
    assert login.location == "/patient/booking"
    assert "最多保留一笔未就诊预约" in browser.get(login.location).text


def test_duplicate_profile_or_username_does_not_claim_an_existing_archive(app, seed):
    def submit(**values):
        browser = app.test_client()
        response = signup(browser, **values)
        return response.status_code, response.location, browser.get(response.location).text

    normal = submit()
    existing = submit(identity_number="DEMO00000000000001", username="different-user")
    duplicate_username = submit(identity_number="DEMO00000000000912")
    for result in (existing, duplicate_username):
        assert result[:2] == normal[:2] == (303, "/login/patient")
        assert "开户申请已提交" in result[2] and "该证件号已登记" not in result[2]
    assert scalar(seed, "SELECT COUNT(*) FROM sys_accounts WHERE patient_id=1 OR username='different-user'") == 0
    assert scalar(seed, "SELECT COUNT(*) FROM patients WHERE identity_number='DEMO00000000000912'") == 0


def test_window_verification_checks_details_and_releases_online_limit(app, client, admin_client, seed):
    browser = app.test_client()
    assert signup(browser).status_code == 303
    saved = account(seed)
    patient_id = saved["patient_id"]
    with browser.session_transaction() as session:
        session.update(account_id=saved["id"], session_version=saved["session_version"])
    assert book(browser, 1).status_code == 303
    second = book(browser, 3)
    assert second.status_code == 409 and "最多保留一笔未就诊预约" in second.text
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id=3") == 4

    edit_path = f"/patients/{patient_id}/edit"
    verify_path = f"/patients/{patient_id}/verify"
    assert admin_client.post(verify_path).status_code == 403
    assert browser.post(verify_path).status_code == 403
    edit = client.get(edit_path)
    assert "确认已核验" in edit.text and PROFILE["phone_number"] not in edit.text
    details = {"identity_number": PROFILE["identity_number"], "phone_number": PROFILE["phone_number"]}
    assert client.post(verify_path, data=details).status_code == 403
    details["csrf_token"] = csrf_token(client)
    wrong = client.post(verify_path, data={**details, "phone_number": "13900000002"})
    assert wrong.status_code == 409 and "核验未通过" in wrong.text
    assert account(seed)["verification_status"] == "online_unverified"
    assert client.post(verify_path, data=details).location == edit_path
    assert account(seed)["verification_status"] == "verified"
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'patient.verify' AND target_id = %s",
                  (patient_id,)) == 1
    assert book(browser, 3).status_code == 303


def test_concurrent_requests_across_schedules_share_the_unverified_limit(app, seed):
    assert signup(app.test_client()).status_code == 303
    saved = account(seed)
    barrier = Barrier(2)

    def submit(schedule_id):
        browser = app.test_client()
        with browser.session_transaction() as session:
            session.update(account_id=saved["id"], session_version=saved["session_version"])
        browser.get("/patient/booking")
        token = csrf_token(browser)
        barrier.wait(timeout=10)
        return browser.post("/registrations", data={"csrf_token": token, "schedule": schedule_id}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (1, 3)))
    assert sorted(results) == [303, 409]
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE patient_id=%s", (saved["patient_id"],)) == 1
    assert scalar(seed, "SELECT SUM(remaining_slots) FROM schedules WHERE id IN (1,3)") == 6
