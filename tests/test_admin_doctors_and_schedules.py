import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from helpers import TEST_PASSWORD, book, csrf_token, execute, row, scalar

from hospital import auth, db


def post(browser, path, **fields):
    return browser.post(path, data={"csrf_token": csrf_token(browser), **fields})


def login(browser, role, username):
    path = f"/login/{role}"
    browser.get(path)
    return post(browser, path, username=username, password=TEST_PASSWORD)


def patient_browser(app, patient_id):
    name = f"patient-{patient_id}"
    with app.app_context():
        auth.insert_account(name, TEST_PASSWORD, "patient", patient_id=patient_id)
    browser = app.test_client()
    assert login(browser, "patient", name).status_code == 303
    return browser


def registrar_books(registrar, schedule_id, patient_id):
    assert registrar.get(f"/booking?schedule={schedule_id}").status_code == 200
    return post(registrar, "/registrations", schedule=schedule_id, patient_id=patient_id)


@pytest.mark.parametrize("beijing_hour", [0, 16])
def test_booking_window_uses_beijing_time_with_utc_database_sessions(app, admin_client, seed, beijing_hour):
    beijing = timezone(timedelta(hours=8))
    now = datetime(2031, 5, 2, beijing_hour, 40, tzinfo=beijing)
    wall_clock = now.replace(tzinfo=None)
    day = now.date()

    @app.before_request
    def use_fixed_utc_clock():
        with db.get_db().cursor() as cursor:
            cursor.execute("SET time_zone = '+00:00', timestamp = %s", (int(now.timestamp()),))

    booking_windows = (
        (1, day, wall_clock - timedelta(minutes=7), wall_clock + timedelta(hours=1), "可预约"),
        (2, day + timedelta(days=1), wall_clock + timedelta(minutes=10), None, "待放号"),
        (3, day, None, wall_clock, "已停挂"),
        (4, day - timedelta(days=1), None, None, "已过期"),
        (5, day, None, None, "已约满"),
    )
    for schedule_id, visit, release, cutoff, _label in booking_windows:
        execute(seed, """
            UPDATE schedules SET visit_date = %s, release_time = %s, booking_deadline = %s WHERE id = %s
        """, (visit, release, cutoff, schedule_id))

    browser = patient_browser(app, 1)
    page = browser.get("/patient/booking?schedule=1")
    assert page.status_code == 200 and "提交挂号" in page.text and "已约满" in page.text
    assert page.text.count('class="schedule-row') == 2
    for schedule_id in (2, 3, 4, 5):
        assert post(browser, "/registrations", schedule=schedule_id).status_code == 409
    assert post(browser, "/registrations", schedule=1).status_code == 303
    assert scalar(seed, "SELECT remaining_slots FROM schedules WHERE id=1") == 2
    for schedule_id, _visit, _release, _cutoff, label in booking_windows:
        editor = admin_client.get(f"/schedules/{schedule_id}/edit")
        assert f"<dt>预约状态</dt><dd>{label}</dd>" in editor.text


def test_doctor_opening_rolls_back_on_duplicate_and_activation_has_two_sessions(app, admin_client, client, seed):
    path = "/doctors/new"
    admin_client.get(path)
    form = dict(name="新增医生", title="主治医师", department_id=1, staff_no="SUN-101",
                license_no="SUN-LIC-101", registration_fee="45.00", action="open")
    assert post(admin_client, path, **form, username="doctor").status_code == 409
    assert scalar(seed, "SELECT COUNT(*) FROM staff WHERE staff_no = 'SUN-101'") == 0
    assert scalar(seed, "SELECT COUNT(*) FROM doctors WHERE license_no = 'SUN-LIC-101'") == 0

    response = post(admin_client, path, **form, username="sun-doctor")
    assert response.status_code == 200 and response.cache_control.no_store
    credential = re.search(r"<code>([\w.-]+)</code>", response.text)[1]
    new_doctor = scalar(seed, "SELECT id FROM doctors WHERE license_no = 'SUN-LIC-101'")
    edit_path = f"/doctors/{new_doctor}/edit"
    account_path = f"/doctors/{new_doctor}/account"
    assert "待激活" in admin_client.get(edit_path).text
    assert credential not in admin_client.get(edit_path).text
    assert post(client, account_path, action="disable").status_code == 403

    first, second = app.test_client(), app.test_client()
    first.get("/activate")
    assert post(first, "/activate", credential=credential, password=TEST_PASSWORD,
                password_confirmation=TEST_PASSWORD).status_code == 303
    assert login(first, "doctor", "sun-doctor").status_code == 303
    assert login(second, "doctor", "sun-doctor").status_code == 303
    assert post(admin_client, account_path, action="disable").status_code == 303
    assert first.get("/records").location == second.get("/records").location == "/login"
    assert "已停用" in admin_client.get(edit_path).text
    assert post(admin_client, account_path, action="enable").status_code == 303
    assert login(second, "doctor", "sun-doctor").status_code == 303
    assert post(admin_client, account_path, action="reset").status_code == 200
    assert second.get("/records").location == "/login"
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'account.disable' AND actor_role = 'admin'") == 1


def test_archived_doctor_account_can_be_opened_once(admin_client, seed):
    path = "/doctors/new"
    admin_client.get(path)
    assert post(admin_client, path, name="仅建档医生", title="医师", department_id=1,
                staff_no="SUN-102", license_no="SUN-LIC-102").status_code == 303
    doctor_id = scalar(seed, "SELECT id FROM doctors WHERE license_no = 'SUN-LIC-102'")
    assert "未开通" in admin_client.get(f"/doctors/{doctor_id}/edit").text
    account_path = f"/doctors/{doctor_id}/account"
    assert post(admin_client, account_path, action="open", username="archived-doctor").status_code == 200
    assert post(admin_client, account_path, action="open", username="second-account").status_code == 409


def test_staff_permissions_change_independently_and_leave_keeps_history(app, admin_client, doctor_client, seed):
    staff_path = "/staff/1/edit"
    admin_client.get(staff_path)
    form = dict(staff_no="D001", name="陈宁", title="主任医师", staff_category="doctor", department_id=1,
                employment_type="contract", status="active", registration_fee="25.00")
    appointment = book(seed, patient_id=1)
    record_path = f"/registrations/{appointment}/record"
    assert post(admin_client, staff_path, **form, can_sign_record="1").status_code == 303
    assert row(seed, "SELECT can_schedule, can_sign_record FROM doctors WHERE id = 1") == {
        "can_schedule": 0, "can_sign_record": 1,
    }
    doctor_client.get(record_path)
    assert post(doctor_client, record_path, diagnosis="测试病历", prescription="测试").status_code == 303
    assert post(admin_client, staff_path, **{**form, "status": "on_leave"}, can_sign_record="0").status_code == 303
    assert "测试病历" in doctor_client.get(record_path).text
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'staff.permissions.change'") == 2
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'staff.status.change'") == 1


def test_extended_schedule_preserves_fee_and_rejects_capacity_below_occupied(admin_client, client, seed):
    admin_client.get("/schedules")
    visit = date.today() + timedelta(days=10)
    form = dict(doctor_id=1, visit_date=visit.isoformat(), time_slot="AM", initial_slots=2,
                room="211", start_time="08:30", end_time="11:00", registration_fee="18.75",
                release_time="2000-01-01T00:00", booking_deadline=f"{visit}T11:00")
    assert post(admin_client, "/schedules", **{**form, "time_slot": "FULL"}).status_code == 400
    assert post(admin_client, "/schedules", **{**form, "end_time": "08:00"}).status_code == 400
    assert post(admin_client, "/schedules", **form).status_code == 303
    schedule = row(seed, "SELECT id, room, registration_fee, total_slots, remaining_slots FROM schedules WHERE visit_date = %s", (visit,))
    assert schedule == {"id": schedule["id"], "room": "211", "registration_fee": Decimal("18.75"),
                        "total_slots": 2, "remaining_slots": 2}
    schedule_id = schedule["id"]
    assert registrar_books(client, schedule_id, 1).status_code == 303
    assert scalar(seed, "SELECT actual_fee FROM registrations WHERE schedule_id = %s", (schedule_id,)) == Decimal("18.75")
    edit_path = f"/schedules/{schedule_id}/edit"
    assert post(admin_client, edit_path, registration_fee="101.00").status_code == 409
    assert post(admin_client, edit_path, **{**form, "doctor_id": 3}).status_code == 409
    assert post(admin_client, edit_path, room="212").status_code == 303
    assert post(admin_client, f"/schedules/{schedule_id}/slots", total_slots=0).status_code == 409
    assert post(admin_client, f"/schedules/{schedule_id}/slots", total_slots=1).status_code == 303
    assert row(seed, "SELECT room, registration_fee, total_slots, remaining_slots FROM schedules WHERE id = %s", (schedule_id,)) == {
        "room": "212", "registration_fee": Decimal("18.75"), "total_slots": 1, "remaining_slots": 0,
    }


def test_suspension_preserves_slots_notifies_only_affected_patients_and_audits(app, admin_client, client, seed):
    affected, unaffected = patient_browser(app, 1), patient_browser(app, 3)
    assert registrar_books(client, 1, 1).status_code == 303
    assert registrar_books(client, 1, 2).status_code == 303
    execute(seed, "UPDATE registrations SET status = 'checked_in', consult_started_at = CURRENT_TIMESTAMP WHERE patient_id = 2")
    admin_client.get("/schedules/1/edit")
    path = "/schedules/1/suspend"
    assert post(admin_client, path, reason="").status_code == 400
    assert post(admin_client, path, reason="门诊临时调整").status_code == 409
    assert scalar(seed, "SELECT COUNT(*) FROM patient_notifications") == 0
    execute(seed, "UPDATE registrations SET consult_started_at = NULL WHERE patient_id = 2")
    assert post(admin_client, path, reason="门诊临时调整").status_code == 303
    assert post(admin_client, path, reason="重复提交").status_code == 303
    assert row(seed, "SELECT status, total_slots, remaining_slots FROM schedules WHERE id = 1") == {
        "status": "suspended", "total_slots": 3, "remaining_slots": 1,
    }
    assert scalar(seed, """
        SELECT COUNT(*) FROM registrations WHERE status = 'cancelled'
        AND cancelled_by_reason = 'suspended' AND slot_released = FALSE
    """) == 2
    assert scalar(seed, "SELECT COUNT(*) FROM registration_events WHERE event_type = 'schedule.suspended'") == 2
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'schedule.suspend' AND actor_role = 'admin'") == 1
    assert "门诊临时调整" in affected.get("/patient/registrations").text
    assert "停诊通知" not in unaffected.get("/patient/registrations").text
    assert registrar_books(client, 1, 3).status_code == 409


def test_admin_unfreeze_restores_online_booking_without_deleting_no_show_history(app, admin_client, client, seed):
    patient = patient_browser(app, 1)
    book(seed, patient_id=1, schedule_id=3, status="no_show")
    execute(seed, "UPDATE patients SET booking_banned_until = CURRENT_TIMESTAMP + INTERVAL 2 DAY, no_show_count = 3 WHERE id = 1")
    patient.get("/patient/booking?schedule=1")
    assert post(patient, "/registrations", schedule=1).status_code == 409
    assert registrar_books(client, 2, 1).status_code == 303

    path = "/admin/patients/1/unfreeze"
    assert "测试患者甲" in admin_client.get("/admin/patients/frozen").text
    assert post(patient, path, reason="越权请求").status_code == 403
    assert post(admin_client, path, reason="").status_code == 400
    assert post(admin_client, path, reason="已核实患者申请").status_code == 303
    assert post(patient, "/registrations", schedule=1).status_code == 303
    assert scalar(seed, "SELECT COUNT(*) FROM registrations WHERE patient_id = 1 AND status = 'no_show'") == 1
    assert row(seed, "SELECT booking_banned_until, unfrozen_by, unfreeze_reason FROM patients WHERE id = 1") == {
        "booking_banned_until": None, "unfrozen_by": 11, "unfreeze_reason": "已核实患者申请",
    }
    assert scalar(seed, "SELECT COUNT(*) FROM audit_logs WHERE action = 'patient.unfreeze' AND actor_role = 'admin'") == 1
