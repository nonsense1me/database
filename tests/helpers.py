"""Shared helpers for the medical record test suite."""
import os
import re

import mysql.connector
from werkzeug.security import generate_password_hash

TEST_PASSWORD = "course-test-pass"
TEST_PASSWORD_HASH = generate_password_hash(TEST_PASSWORD)
TEST_PHONE = "13900000009"
ACCOUNT_IDS = {"doctor": 1, "doctor2": 2, "admin": 11, "registrar": 12}

TEST_DATABASE = os.environ.get("TEST_MYSQL_DATABASE", "hospital_registration_test")
if re.fullmatch(r"[A-Za-z0-9_]+_test", TEST_DATABASE) is None:
    raise ValueError("TEST_MYSQL_DATABASE 必须是名称以 _test 结尾的独立测试库。")

TABLES_IN_DELETE_ORDER = (
    "patient_notifications",
    "registration_events",
    "medical_record_revisions",
    "account_tokens",
    "audit_logs",
    "medical_records",
    "registrations",
    "schedules",
    "sys_accounts",
    "patients",
    "doctors",
    "staff",
    "departments",
)

DEPARTMENTS = (
    (1, "全科医学科"),
    (2, "骨科"),
    (3, "眼科"),
)

DOCTORS = (
    (1, "陈宁", "主任医师", 1),
    (2, "周晴", "主治医师", 1),
    (3, "林川", "副主任医师", 2),
    (4, "许安", "主治医师", 3),
)

PATIENTS = (
    (1, "测试患者甲", "DEMO00000000000001"),
    (2, "测试患者乙", "DEMO00000000000002"),
    (3, "测试患者丙", "DEMO00000000000003"),
)


def connection_settings():
    return {
        "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER", "hospital_app"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
    }


def connect(database=TEST_DATABASE):
    return mysql.connector.connect(
        **connection_settings(),
        database=database,
        charset="utf8mb4",
        autocommit=True,
        connection_timeout=5,
    )


def clear(conn):
    with conn.cursor() as cursor:
        for table in TABLES_IN_DELETE_ORDER:
            cursor.execute("DELETE FROM {}".format(table))


def seed_base_data(conn, visit_dates):
    """Insert the fixed departments, doctors, patients and schedules."""
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO departments (id, name) VALUES (%s, %s)", DEPARTMENTS
        )
        cursor.executemany(
            """
            INSERT INTO staff (id, staff_no, name, title, department_id, staff_category, employment_type)
            VALUES (%s, %s, %s, %s, %s, 'doctor', 'contract')
            """,
            [(i, f"D{i:03}", name, title, dept) for i, name, title, dept in DOCTORS],
        )
        cursor.executemany(
            "INSERT INTO doctors (id, staff_id, registration_fee) VALUES (%s, %s, 25.00)",
            [(i, i) for i, *_ in DOCTORS],
        )
        cursor.execute("""
            INSERT INTO staff (id, staff_no, name, title, department_id, staff_category, employment_type) VALUES
            (11, 'A011', '管理员', '主任', 1, 'administration', 'contract'),
            (12, 'A012', '挂号员', '职员', 1, 'administration', 'contract')
        """)
        cursor.executemany(
            "INSERT INTO sys_accounts (id, staff_id, username, password_hash, role) VALUES (%s, %s, %s, %s, %s)",
            [(i, i, name, TEST_PASSWORD_HASH, role) for i, name, role in (
                (1, "doctor", "doctor"), (2, "doctor2", "doctor"),
                (11, "admin", "admin"), (12, "registrar", "registrar"),
            )],
        )
        cursor.executemany(
            "INSERT INTO patients (id, name, identity_number) VALUES (%s, %s, %s)",
            PATIENTS,
        )
        cursor.executemany(
            "INSERT INTO schedules (id, visit_date, remaining_slots, doctor_id, department_id) VALUES (%s, %s, %s, %s, %s)",
            [(*schedule, DOCTORS[schedule[3] - 1][3]) for schedule in visit_dates],
        )


def book(conn, patient_id=1, schedule_id=1, status="booked"):
    """Create a registration directly and return its id."""
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO registrations (status, patient_id, schedule_id) VALUES (%s, %s, %s)",
            (status, patient_id, schedule_id),
        )
        return cursor.lastrowid


def add_record(conn, registration_id, diagnosis="复诊诊断", prescription="复诊处方"):
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO medical_records (diagnosis, prescription, registration_id) VALUES (%s, %s, %s)",
            (diagnosis, prescription, registration_id),
        )
        return cursor.lastrowid


def add_patient(conn, name, identity_number):
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
            (name, identity_number),
        )
        return cursor.lastrowid


def record_url(registration_id):
    return "/registrations/{}/record".format(registration_id)


def scalar(conn, sql, parameters=()):
    with conn.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchone()[0]


def execute(conn, sql, parameters=()):
    with conn.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.rowcount


def row(conn, sql, parameters=()):
    with conn.cursor(dictionary=True) as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchone()


def use_account(client, username):
    """Authenticate the test session using a fixture account."""
    with client.session_transaction() as session:
        session["account_id"] = ACCOUNT_IDS[username]
        session["session_version"] = 1
    return client


def csrf_token(client):
    with client.session_transaction() as session:
        return session.get("csrf_token", "")


def issue_patient_code(registrar, patient_id, *, reset=False, phone_number=TEST_PHONE):
    action = "password-reset" if reset else "account"
    path = f"/patients/{patient_id}/{action}"
    assert registrar.get(path).status_code == 200
    response = registrar.post(path, data={
        "csrf_token": csrf_token(registrar), "identity_number": f"DEMO{patient_id:014d}",
        "phone_number": phone_number,
    })
    assert response.status_code == 200 and response.cache_control.no_store
    return re.search(r'id="issued-patient-code">([^<]+)', response.text)[1]


def redeem_patient_code(browser, code, *, patient_id=1, username=None, password=TEST_PASSWORD):
    path = "/patient/activate" if username is not None else "/reset-password"
    assert browser.get(path).status_code == 200
    fields = {
        "csrf_token": csrf_token(browser), "credential": code,
        "password": password, "password_confirmation": password,
    }
    if username is not None:
        fields.update(username=username, patient_id=patient_id)
    return browser.post(path, data=fields)
