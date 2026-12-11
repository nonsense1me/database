from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from helpers import (
    TEST_PASSWORD, TEST_PHONE, add_record, book, csrf_token, execute,
    issue_patient_code, redeem_patient_code, row, scalar,
)
from hospital.account_lifecycle import digest


def login(browser, username, password=TEST_PASSWORD):
    assert browser.get("/login/patient").status_code == 200
    return browser.post("/login/patient", data={
        "csrf_token": csrf_token(browser), "username": username, "password": password,
    })


def test_window_activation_retains_old_patient_history_and_masks_identifiers(app, client, seed):
    old_booking = book(seed, patient_id=1, status="completed")
    add_record(seed, old_booking, prescription="原档案的已确认病历")
    other_booking = book(seed, patient_id=2, status="completed")
    add_record(seed, other_booking)
    original_code = issue_patient_code(client, 1)
    replacement = issue_patient_code(client, 1)
    assert replacement != original_code
    assert scalar(seed, "SELECT COUNT(*) FROM sys_accounts WHERE patient_id = 1") == 0
    recorded = row(seed, "SELECT selector_digest, digest FROM account_tokens WHERE revoked_at IS NULL")
    selector, secret = replacement.split(".")
    assert bytes(recorded["selector_digest"]) == digest(selector)
    assert bytes(recorded["digest"]) == digest(secret)

    browser = app.test_client()
    stale = redeem_patient_code(browser, original_code, username="archive-patient")
    assert stale.status_code == 400 and "凭据无法使用" in stale.text
    mismatched = redeem_patient_code(browser, replacement, patient_id=2, username="archive-patient")
    assert mismatched.status_code == 400 and "凭据无法使用" in mismatched.text
    assert redeem_patient_code(browser, replacement, username="archive-patient").status_code == 303
    assert redeem_patient_code(browser, replacement, username="another-patient").status_code == 400
    assert scalar(seed, "SELECT patient_id FROM sys_accounts WHERE username='archive-patient'") == 1
    assert login(browser, "archive-patient").status_code == 303
    assert "原档案的已确认病历" in browser.get(f"/patient/registrations/{old_booking}/record").text
    forbidden = browser.get(f"/patient/registrations/{other_booking}/record")
    nonexistent = browser.get(f"/patient/registrations/{other_booking + 5000}/record")
    assert forbidden.status_code == nonexistent.status_code == 404
    assert forbidden.text == nonexistent.text
    assert scalar(seed, "SELECT status FROM registrations WHERE id=%s", (other_booking,)) == "completed"

    editor = client.get("/patients/1/edit").text
    assert "****0009" in editor and TEST_PHONE not in editor
    assert "DEMO00000000000001" not in editor and "archive-patient" not in editor


def test_reset_requires_window_verification_and_invalidates_older_session(app, client, admin_client, seed):
    assert redeem_patient_code(app.test_client(), issue_patient_code(client, 1), username="safe-patient").status_code == 303
    existing = app.test_client()
    assert login(existing, "safe-patient").status_code == 303
    assert admin_client.get("/patients/1/password-reset").status_code == 403
    assert existing.get("/patients/1/password-reset").status_code == 403

    assert client.get("/patients/1/password-reset").status_code == 200
    rejected = client.post("/patients/1/password-reset", data={
        "csrf_token": csrf_token(client), "identity_number": "DEMO00000000000001",
        "phone_number": "13900000008",
    })
    assert rejected.status_code == 409 and "safe-patient" not in rejected.text
    code = issue_patient_code(client, 1, reset=True)
    browser = app.test_client()
    assert redeem_patient_code(browser, code, password="changed-patient-pass").status_code == 303
    assert scalar(seed, "SELECT session_version FROM sys_accounts WHERE patient_id = 1") == 2
    assert existing.get("/patient/registrations").location == "/login"
    assert login(browser, "safe-patient", password=TEST_PASSWORD).status_code == 401
    assert login(browser, "safe-patient", password="changed-patient-pass").status_code == 303
    assert redeem_patient_code(browser, code).status_code == 400


def test_codes_expire_and_lock_after_five_wrong_attempts(app, client, seed):
    browser = app.test_client()
    expired = issue_patient_code(client, 1)
    execute(seed, "UPDATE account_tokens SET expires_at = UTC_TIMESTAMP() - INTERVAL 1 MINUTE")
    expired_result = redeem_patient_code(browser, expired, username="unused-account")
    assert expired_result.status_code == 400 and "凭据无法使用" in expired_result.text
    code = issue_patient_code(client, 1)
    bad_code = code[:-1] + ("A" if code[-1] != "A" else "B")
    for _ in range(5):
        result = redeem_patient_code(browser, bad_code, username="unused-account")
        assert result.status_code == 400 and "凭据无法使用" in result.text
    assert redeem_patient_code(browser, code, username="unused-account").status_code == 400
    assert scalar(seed, "SELECT MAX(failed_attempts) FROM account_tokens") == 5
    assert scalar(seed, "SELECT COUNT(*) FROM sys_accounts WHERE patient_id = 1") == 0


def test_concurrent_activation_consumes_the_code_once(app, client, seed):
    code = issue_patient_code(client, 1)
    barrier = Barrier(2)

    def activate(username):
        browser = app.test_client()
        barrier.wait(timeout=10)
        return redeem_patient_code(browser, code, username=username).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(activate, ["first-attempt", "second-attempt"])) == [303, 400]
    assert scalar(seed, "SELECT COUNT(*) FROM sys_accounts WHERE patient_id = 1") == 1
    assert scalar(seed, "SELECT COUNT(*) FROM account_tokens WHERE used_at IS NOT NULL") == 1
