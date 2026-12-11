from concurrent.futures import ThreadPoolExecutor

import pytest

from helpers import TEST_PASSWORD, book, csrf_token, execute, issue_patient_code, record_url, redeem_patient_code, row, scalar

from hospital import db
from hospital.account_lifecycle import (
    change_password,
    insert_account,
    issue_token,
    redeem_token,
)
from hospital.auth import disable_account, enable_account, open_pending_account, reissue_account_credential


NEW_PASSWORD = "new-course-test-pass"


def login(browser, role, username, password=TEST_PASSWORD):
    path = f"/login/{role}"
    browser.get(path)
    return browser.post(path, data={"csrf_token": csrf_token(browser), "username": username, "password": password})


def auth_transaction(app, action, *args, **kwargs):
    with app.app_context(), db.transaction() as cursor:
        return action(cursor, *args, **kwargs)


def submit_credential(browser, path, credential, password=NEW_PASSWORD):
    page = browser.get(path)
    assert page.status_code == 200 and page.cache_control.no_store
    return browser.post(path, data={
        "csrf_token": csrf_token(browser), "credential": credential,
        "password": password, "password_confirmation": password,
    })


def test_opening_doctor_and_issuing_code_roll_back_with_caller(app, seed):
    with pytest.raises(RuntimeError, match="rollback after issuing"):
        with app.app_context(), db.transaction() as cursor:
            cursor.execute("UPDATE doctors SET can_sign_record = FALSE WHERE staff_id = 3")
            open_pending_account(cursor, "rollback-doctor", "doctor", staff_id=3)
            raise RuntimeError("rollback after issuing")

    assert scalar(seed, "SELECT can_sign_record FROM doctors WHERE staff_id = 3") == 1
    assert scalar(seed, "SELECT COUNT(*) FROM sys_accounts WHERE staff_id = 3") == 0
    assert scalar(seed, "SELECT COUNT(*) FROM account_tokens") == 0
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs") == 0


def test_reissued_activation_replaces_code_and_recovers_pending_account(app, seed):
    account_id, first = auth_transaction(app, open_pending_account, "new-doctor", "doctor", staff_id=3)
    assert auth_transaction(app, disable_account, account_id)
    assert auth_transaction(app, enable_account, account_id)
    assert row(seed, "SELECT account_status, password_hash, session_version FROM sys_accounts WHERE id = %s", (account_id,)) == {
        "account_status": "pending_activation", "password_hash": None, "session_version": 3,
    }
    second = auth_transaction(app, reissue_account_credential, account_id, "activate")
    latest = auth_transaction(app, reissue_account_credential, account_id, "activate")
    assert len({first, second, latest}) == 3
    assert scalar(seed, "SELECT session_version FROM sys_accounts WHERE id = %s", (account_id,)) == 5

    browser = app.test_client()
    assert browser.post("/activate", data={"credential": latest, "password": NEW_PASSWORD}).status_code == 403
    for previous in (first, second):
        invalid = submit_credential(browser, "/activate", previous)
        assert invalid.status_code == 400 and previous not in invalid.text
    success = submit_credential(browser, "/activate", latest)
    assert success.status_code == 303 and success.location == "/login"
    assert submit_credential(browser, "/activate", latest).status_code == 400
    assert login(browser, "doctor", "new-doctor", NEW_PASSWORD).status_code == 303


def test_reset_issuance_and_enable_invalidate_sessions(app, seed):
    old, other = app.test_client(), app.test_client()
    assert login(old, "admin", "admin").status_code == 303
    reset = auth_transaction(app, reissue_account_credential, 11, "reset")
    assert old.get("/schedules").location == "/login"
    assert submit_credential(other, "/activate", reset).status_code == 400
    assert submit_credential(other, "/reset-password", reset).status_code == 303
    assert submit_credential(other, "/reset-password", reset).status_code == 400
    assert login(other, "admin", "admin", NEW_PASSWORD).status_code == 303
    assert auth_transaction(app, disable_account, 11)
    assert auth_transaction(app, enable_account, 11)
    assert not auth_transaction(app, enable_account, 11)
    assert other.get("/schedules").location == "/login"
    assert login(other, "admin", "admin", TEST_PASSWORD).status_code == 401
    assert login(other, "admin", "admin", NEW_PASSWORD).status_code == 303
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'account.enable' AND target_id = 11") == 1


def test_activation_is_one_time_and_disable_revokes_existing_session(app, seed):
    with app.app_context(), db.transaction() as cursor:
        account_id = insert_account(cursor, "pending-doctor", None, "doctor", staff_id=3)
        credential = issue_token(cursor, "activate", account_id=account_id)

    browser, second_browser = app.test_client(), app.test_client()
    assert login(browser, "doctor", "pending-doctor", NEW_PASSWORD).status_code == 401
    assert scalar(seed, "SELECT password_hash FROM sys_accounts WHERE id = %s", (account_id,)) is None
    token = row(seed, "SELECT LENGTH(digest) AS hash_len, TIMESTAMPDIFF(HOUR, UTC_TIMESTAMP(6), expires_at) AS hours "
                      "FROM account_tokens WHERE account_id = %s", (account_id,))
    assert token["hash_len"] == 32 and token["hours"] in {23, 24}
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(
            lambda _: auth_transaction(app, redeem_token, "activate", credential, NEW_PASSWORD),
            range(2),
        ))
    assert results.count(account_id) == results.count(None) == 1
    assert login(browser, "doctor", "pending-doctor", NEW_PASSWORD).status_code == 303
    assert login(second_browser, "doctor", "pending-doctor", NEW_PASSWORD).status_code == 303
    assert browser.get("/records").status_code == 200
    assert auth_transaction(app, disable_account, account_id)
    assert browser.get("/records").status_code == 303
    assert second_browser.get("/records").location == "/login"
    assert login(second_browser, "doctor", "pending-doctor", NEW_PASSWORD).status_code == 401
    with browser.session_transaction() as cookie:
        assert "account_id" not in cookie
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE target_id = %s AND action = 'account.disable'",
                  (account_id,)) == 1


def test_expired_replaced_and_failed_codes_are_rejected(app, seed):
    first = auth_transaction(app, issue_token, "reset", account_id=11)
    latest = auth_transaction(app, issue_token, "reset", account_id=11)
    assert auth_transaction(app, redeem_token, "reset", first, NEW_PASSWORD) is None
    selector, secret = latest.split(".")
    invalid = selector + "." + ("B" if secret[0] == "A" else "A") + secret[1:]
    count = app.config["HOSPITAL_RULES"].get("token.max_failed_attempts", 5)
    for _ in range(count):
        assert auth_transaction(app, redeem_token, "reset", invalid, NEW_PASSWORD) is None
    assert auth_transaction(app, redeem_token, "reset", latest, NEW_PASSWORD) is None
    assert scalar(seed, "SELECT MAX(failed_attempts) FROM account_tokens WHERE account_id = 11") == count
    expired = auth_transaction(app, issue_token, "reset", account_id=11)
    execute(seed, "UPDATE account_tokens SET expires_at = UTC_TIMESTAMP(6) - INTERVAL 1 SECOND WHERE revoked_at IS NULL")
    assert auth_transaction(app, redeem_token, "reset", expired, NEW_PASSWORD) is None


def test_archive_activation_links_original_patient_after_identity_check(app, seed):
    registration_id = book(seed, patient_id=2)
    credential = auth_transaction(app, issue_token, "activate", patient_id=2)
    assert auth_transaction(app, redeem_token, "activate", credential, NEW_PASSWORD,
                            patient_id=1, username="archive") is None
    account_id = auth_transaction(app, redeem_token, "activate", credential, NEW_PASSWORD,
                                  patient_id=2, username="archive")
    assert scalar(seed, "SELECT patient_id FROM sys_accounts WHERE id = %s", (account_id,)) == 2
    assert scalar(seed, "SELECT patient_id FROM registrations WHERE id = %s", (registration_id,)) == 2
    assert auth_transaction(app, issue_token, "activate", patient_id=2) is None
    browser = app.test_client()
    assert login(browser, "patient", "archive", NEW_PASSWORD).status_code == 303
    assert browser.get("/patient/registrations").status_code == 200


def test_reset_and_password_change_invalidate_separate_browser_sessions(app):
    old, other = app.test_client(), app.test_client()
    assert login(old, "admin", "admin").status_code == 303
    assert login(other, "admin", "admin").status_code == 303
    credential = auth_transaction(app, issue_token, "reset", account_id=11)
    assert other.get("/schedules").status_code == 200
    assert auth_transaction(app, redeem_token, "reset", credential, NEW_PASSWORD) == 11
    assert old.get("/schedules").status_code == other.get("/schedules").status_code == 303
    assert login(old, "admin", "admin", NEW_PASSWORD).status_code == 303
    assert auth_transaction(app, change_password, 11, NEW_PASSWORD, TEST_PASSWORD)
    assert old.get("/schedules").status_code == 303


def test_login_schedule_eligibility_and_signing_are_independent(app, seed):
    own = book(seed, patient_id=1, schedule_id=1)
    execute(seed, "UPDATE doctors SET can_schedule = FALSE, can_sign_record = FALSE WHERE id = 1")
    execute(seed, "UPDATE staff SET status = 'on_leave' WHERE id = 1")
    doctor = app.test_client()
    assert login(doctor, "doctor", "doctor").status_code == 303
    assert doctor.get(record_url(own)).status_code == 200
    payload = {"diagnosis": "测试", "prescription": "测试", "csrf_token": csrf_token(doctor)}
    assert doctor.post(record_url(own), data=payload).status_code == 409
    execute(seed, "UPDATE staff SET status = 'active' WHERE id = 1")
    execute(seed, "UPDATE doctors SET can_sign_record = TRUE WHERE id = 1")
    assert doctor.post(record_url(own), data=payload).status_code == 303


def test_returning_staff_cannot_reuse_pre_departure_session_or_token(app, admin_client, seed):
    doctor = app.test_client()
    assert login(doctor, "doctor", "doctor").status_code == 303
    reset = auth_transaction(app, issue_token, "reset", account_id=1)
    path = "/staff/1/edit"
    admin_client.get(path)
    form = {
        "csrf_token": csrf_token(admin_client), "staff_no": "D001", "name": "陈宁", "title": "主任医师",
        "staff_category": "doctor", "department_id": "1", "employment_type": "contract",
        "can_schedule": "1", "registration_fee": "25.00",
    }
    assert admin_client.post(path, data={**form, "status": "departed"}).status_code == 303
    assert admin_client.post(path, data={**form, "status": "active"}).status_code == 303
    assert doctor.get("/records").status_code == 303
    assert auth_transaction(app, redeem_token, "reset", reset, NEW_PASSWORD) is None
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'staff.depart' AND actor_role = 'admin'") == 1
    assert login(doctor, "doctor", "doctor").status_code == 303


def test_patient_queries_only_return_masked_identity_and_phone(app, seed):
    execute(seed, "UPDATE patients SET phone_number = '13812345678' WHERE id = 1")
    execute(seed, "UPDATE patients SET phone_number = '1234567' WHERE id = 2")
    with app.app_context():
        patient, short, absent = db.list_patients("")
        assert patient["masked_phone"] == "138****5678"
        assert short["masked_phone"] == "****"
        assert absent["masked_phone"] is None
        assert db.get_patient(1)["masked_identity_number"] == "**************0001"
        assert "identity_number" not in patient and "phone_number" not in patient


def test_browser_audit_tracks_account_open_cancellation_and_record_confirmation(
        app, client, doctor_client, seed):
    password = "only-for-audit-regression"
    code = issue_patient_code(client, 1)
    assert redeem_patient_code(app.test_client(), code, username="audit-patient", password=password).status_code == 303
    cancelled = book(seed, patient_id=1)
    client.get("/registrations")
    assert client.post(f"/registrations/{cancelled}/cancel", data={
        "csrf_token": csrf_token(client), "reason": "验收退号",
    }).status_code == 303
    own_record = book(seed, patient_id=2)
    doctor_client.get(record_url(own_record))
    assert doctor_client.post(record_url(own_record), data={
        "csrf_token": csrf_token(doctor_client), "diagnosis": "audit-private-diagnosis", "prescription": "audit-private-prescription",
    }).status_code == 303
    with app.app_context():
        events = db.fetch_all("SELECT actor_role, action, reason, details FROM audit_logs ORDER BY id")
    assert [(event["actor_role"], event["action"]) for event in events] == [
        ("registrar", "token.issue.activate"), ("registrar", "patient.verify"),
        ("system", "account.open"), ("patient", "token.redeem.activate"),
        ("registrar", "registration.cancel"), ("doctor", "record.confirm"),
    ]
    logged = str(events)
    for private in (
        code, password, "audit-patient", "audit-private-diagnosis", "audit-private-prescription", "DEMO00000000000001",
    ):
        assert private not in logged


def test_patient_cannot_read_draft_even_if_appointment_is_completed(app, seed):
    auth_transaction(app, insert_account, "draft-reader", TEST_PASSWORD, "patient", patient_id=1)
    registration = book(seed, patient_id=1, status="completed")
    execute(seed, """
        INSERT INTO medical_records (registration_id, status, diagnosis, prescription)
        VALUES (%s, 'draft', '未确认诊断', '未确认处方')
    """, (registration,))
    execute(seed, "UPDATE patients SET phone_number = '13812345678' WHERE id = 1")
    browser = app.test_client()
    assert login(browser, "patient", "draft-reader").status_code == 303
    draft = browser.get(f"/patient/registrations/{registration}/record")
    missing = browser.get("/patient/registrations/4294967295/record")
    assert draft.status_code == missing.status_code == 404
    assert draft.text == missing.text
