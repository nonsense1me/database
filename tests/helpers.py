"""Shared helpers for the medical record test suite."""
import os

import mysql.connector

TEST_DATABASE = os.environ.get("TEST_MYSQL_DATABASE", "hospital_registration_test")
REPOSITORY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA_FILE = os.path.join(REPOSITORY_ROOT, "sql", "schema.sql")

TABLES_IN_DELETE_ORDER = (
    "medical_records",
    "registrations",
    "schedules",
    "patients",
    "doctors",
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


def schema_text():
    with open(SCHEMA_FILE, encoding="utf-8") as handle:
        return handle.read()


def clear(conn):
    with conn.cursor() as cursor:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in TABLES_IN_DELETE_ORDER:
            cursor.execute("DELETE FROM {}".format(table))
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")


def seed_base_data(conn, visit_dates):
    """Insert the fixed departments, doctors, patients and schedules."""
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO departments (id, name) VALUES (%s, %s)", DEPARTMENTS
        )
        cursor.executemany(
            "INSERT INTO doctors (id, name, title, department_id) VALUES (%s, %s, %s, %s)",
            DOCTORS,
        )
        cursor.executemany(
            "INSERT INTO patients (id, name, identity_number) VALUES (%s, %s, %s)",
            PATIENTS,
        )
        cursor.executemany(
            "INSERT INTO schedules (id, visit_date, remaining_slots, doctor_id) VALUES (%s, %s, %s, %s)",
            visit_dates,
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


def csrf_token(client):
    with client.session_transaction() as session:
        return session.get("csrf_token", "")
