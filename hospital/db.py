from pathlib import Path

import click
import mysql.connector
from flask import current_app, g
from flask.cli import with_appcontext


SQL_DIRECTORY = Path(__file__).resolve().parent.parent / "sql"
MAX_REMAINING_SLOTS = 2_147_483_647
MASKED_PATIENT_IDENTITY = """
    CASE WHEN CHAR_LENGTH(p.identity_number) = 18
        THEN CONCAT('**************', RIGHT(p.identity_number, 4))
        ELSE '******************'
    END AS masked_identity_number
"""


class ScheduleUnavailable(Exception):
    """The selected schedule has no bookable slots."""


class RegistrationNotFound(Exception):
    """The registration id does not exist."""


class DuplicateMedicalRecord(Exception):
    """The registration already has a medical record."""


def get_db():
    if "db" not in g:
        g.db = mysql.connector.connect(
            **current_app.config["MYSQL"],
            charset="utf8mb4",
            autocommit=True,
            connection_timeout=5,
        )
    return g.db


def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def fetch_all(sql, parameters=()):
    with get_db().cursor(dictionary=True) as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchall()


def list_patients(query):
    return fetch_all(
        f"""
        SELECT p.id, p.name, {MASKED_PATIENT_IDENTITY}
        FROM patients AS p
        WHERE LOCATE(%s, p.name) > 0 OR %s = ''
        ORDER BY p.id
        """,
        (query, query),
    )


def get_patient(patient_id):
    rows = fetch_all(
        f"""
        SELECT p.id, p.name, {MASKED_PATIENT_IDENTITY},
               EXISTS (SELECT 1 FROM registrations AS r WHERE r.patient_id = p.id)
                   AS has_registrations
        FROM patients AS p
        WHERE p.id = %s
        """,
        (patient_id,),
    )
    return rows[0] if rows else None


def update_patient(patient_id, name, identity_number):
    with get_db().cursor() as cursor:
        cursor.execute(
            """
            UPDATE patients
            SET name = %s, identity_number = COALESCE(%s, identity_number)
            WHERE id = %s
            """,
            (name, identity_number or None, patient_id),
        )
        return cursor.rowcount


def delete_patient(patient_id):
    with get_db().cursor() as cursor:
        # The registration foreign key also protects against concurrent bookings.
        cursor.execute("DELETE FROM patients WHERE id = %s", (patient_id,))
        return cursor.rowcount


def list_schedules(department_id, doctor_id, *, visit_date=None, include_past=False):
    return fetch_all(
        """
        SELECT s.id, s.id AS schedule_id, s.visit_date, s.remaining_slots,
               s.doctor_id, d.name AS doctor_name, d.title,
               dept.id AS department_id, dept.name AS department_name
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN departments AS dept ON dept.id = d.department_id
        WHERE (%s OR s.visit_date >= CURRENT_DATE)
          AND (%s IS NULL OR dept.id = %s)
          AND (%s IS NULL OR d.id = %s)
          AND (%s IS NULL OR s.visit_date = %s)
        ORDER BY s.visit_date, dept.id, d.id, s.id
        """,
        (include_past, department_id, department_id, doctor_id, doctor_id, visit_date, visit_date),
    )


def list_schedule_doctors():
    return fetch_all(
        """
        SELECT d.id, d.name, dept.name AS department_name
        FROM doctors AS d
        JOIN departments AS dept ON dept.id = d.department_id
        ORDER BY dept.id, d.name, d.id
        """
    )


def get_schedule(schedule_id):
    rows = fetch_all(
        """
        SELECT s.id, s.doctor_id, s.visit_date, s.remaining_slots,
               EXISTS (SELECT 1 FROM registrations AS r WHERE r.schedule_id = s.id)
                   AS has_registrations
        FROM schedules AS s
        WHERE s.id = %s
        """,
        (schedule_id,),
    )
    return rows[0] if rows else None


def create_schedule(doctor_id, visit_date, remaining_slots):
    with get_db().cursor() as cursor:
        cursor.execute(
            "INSERT INTO schedules (doctor_id, visit_date, remaining_slots) VALUES (%s, %s, %s)",
            (doctor_id, visit_date, remaining_slots),
        )
        return cursor.lastrowid


def update_schedule(schedule_id, doctor_id, visit_date):
    with get_db().cursor() as cursor:
        # 已有挂号的排班不允许更换医生或出诊日期：挂号/病历查询按 schedule → doctor 实时关联，
        # 改了会让历史挂号显示成新医生、新科室或新日期。余号仍可通过 adjust_schedule_slots 调整。
        cursor.execute(
            """
            UPDATE schedules AS s
            SET s.doctor_id = %s, s.visit_date = %s
            WHERE s.id = %s
              AND (NOT EXISTS (SELECT 1 FROM registrations AS r WHERE r.schedule_id = s.id)
                   OR (s.doctor_id = %s AND s.visit_date = %s))
            """,
            (doctor_id, visit_date, schedule_id, doctor_id, visit_date),
        )
        return cursor.rowcount


def adjust_schedule_slots(schedule_id, delta):
    with get_db().cursor() as cursor:
        # MySQL applies the delta to the same row that the booking transaction locks.
        cursor.execute(
            """
            UPDATE schedules
            SET remaining_slots = remaining_slots + %s
            WHERE id = %s AND remaining_slots + %s BETWEEN 0 AND %s
            """,
            (delta, schedule_id, delta, MAX_REMAINING_SLOTS),
        )
        return cursor.rowcount == 1


def create_registration(patient_id, schedule_id):
    connection = get_db()
    connection.start_transaction()
    try:
        with connection.cursor() as cursor:
            # InnoDB locks the schedule row and checks availability for each writer.
            cursor.execute(
                """
                UPDATE schedules
                SET remaining_slots = remaining_slots - 1
                WHERE id = %s AND remaining_slots > 0 AND visit_date >= CURRENT_DATE
                """,
                (schedule_id,),
            )
            if cursor.rowcount != 1:
                raise ScheduleUnavailable

            cursor.execute(
                "INSERT INTO registrations (patient_id, schedule_id) VALUES (%s, %s)",
                (patient_id, schedule_id),
            )
            registration_id = cursor.lastrowid
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return registration_id


REGISTRATION_COLUMNS = f"""
    r.id, r.registered_at, r.status,
    p.id AS patient_id, p.name AS patient_name, {MASKED_PATIENT_IDENTITY},
    s.id AS schedule_id, s.visit_date,
    doc.id AS doctor_id, doc.name AS doctor_name, doc.title,
    dept.id AS department_id, dept.name AS department_name
"""

REGISTRATION_JOINS = """
    FROM registrations AS r
    JOIN patients AS p ON p.id = r.patient_id
    JOIN schedules AS s ON s.id = r.schedule_id
    JOIN doctors AS doc ON doc.id = s.doctor_id
    JOIN departments AS dept ON dept.id = doc.department_id
"""

MEDICAL_RECORD_COLUMNS = """
    m.id, m.diagnosis, m.prescription, m.registration_id,
    r.registered_at, r.status,
    p.name AS patient_name,
    s.visit_date,
    doc.name AS doctor_name, doc.title,
    dept.name AS department_name
"""


def get_registration(registration_id):
    """Registration detail with its patient, schedule, doctor and department."""
    rows = fetch_all(
        "SELECT" + REGISTRATION_COLUMNS + REGISTRATION_JOINS + "WHERE r.id = %s",
        (registration_id,),
    )
    return rows[0] if rows else None


def get_medical_record(registration_id):
    rows = fetch_all(
        """
        SELECT id, diagnosis, prescription, registration_id
        FROM medical_records
        WHERE registration_id = %s
        """,
        (registration_id,),
    )
    return rows[0] if rows else None


def list_medical_records(registration_id=None, patient_name=None, limit=100):
    """Medical records joined with their registration context, newest first.

    The patient name filter uses INSTR so '%' and '_' match literally instead of
    acting as LIKE wildcards.
    """
    return fetch_all(
        "SELECT"
        + MEDICAL_RECORD_COLUMNS
        + """
        FROM medical_records AS m
        JOIN registrations AS r ON r.id = m.registration_id
        JOIN patients AS p ON p.id = r.patient_id
        JOIN schedules AS s ON s.id = r.schedule_id
        JOIN doctors AS doc ON doc.id = s.doctor_id
        JOIN departments AS dept ON dept.id = doc.department_id
        WHERE (%s IS NULL OR m.registration_id = %s)
          AND (%s IS NULL OR INSTR(p.name, %s) > 0)
        ORDER BY m.id DESC
        LIMIT %s
        """,
        (registration_id, registration_id, patient_name, patient_name, limit),
    )


def list_registrations_without_record(limit=20):
    """Registrations that still need a medical record, plus the unpaged total."""
    rows = fetch_all(
        "SELECT"
        + REGISTRATION_COLUMNS
        + REGISTRATION_JOINS
        + """
        WHERE NOT EXISTS (
            SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id
        )
        ORDER BY s.visit_date DESC, r.id DESC
        LIMIT %s
        """,
        (limit,),
    )
    totals = fetch_all(
        """
        SELECT COUNT(*) AS total
        FROM registrations AS r
        WHERE NOT EXISTS (
            SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id
        )
        """
    )
    return rows, totals[0]["total"]


def create_medical_record(registration_id, diagnosis, prescription):
    """Insert the medical record and close the registration in one transaction.

    The registration row is locked before the duplicate check, so two concurrent
    submissions serialise here and the second one raises DuplicateMedicalRecord
    instead of surfacing a raw unique-key error.
    """
    connection = get_db()
    connection.start_transaction()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM registrations WHERE id = %s FOR UPDATE",
                (registration_id,),
            )
            if cursor.fetchone() is None:
                raise RegistrationNotFound

            cursor.execute(
                "SELECT id FROM medical_records WHERE registration_id = %s",
                (registration_id,),
            )
            if cursor.fetchone() is not None:
                raise DuplicateMedicalRecord

            cursor.execute(
                """
                INSERT INTO medical_records (diagnosis, prescription, registration_id)
                VALUES (%s, %s, %s)
                """,
                (diagnosis, prescription, registration_id),
            )
            record_id = cursor.lastrowid

            cursor.execute(
                "UPDATE registrations SET status = 'completed' WHERE id = %s",
                (registration_id,),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return record_id


@click.command("init-db")
@click.option("--seed", is_flag=True, help="Load the course demo data.")
@with_appcontext
def init_db_command(seed):
    scripts = ["schema.sql", "seed.sql"] if seed else ["schema.sql"]
    try:
        connection = get_db()
        for script in scripts:
            with connection.cursor() as cursor:
                cursor.execute((SQL_DIRECTORY / script).read_text(encoding="utf-8"))
                while cursor.nextset():
                    pass
    except mysql.connector.Error as error:
        if "db" in g:
            g.db.rollback()
        raise click.ClickException(str(error)) from error
    click.echo("Database tables and demo data are ready." if seed else "Database tables are ready.")


# ---------- 科室与医生（小孙）----------
# 排班和挂号模块需要科室、医生数据时，可以直接调用下面的 list_* / get_* 函数。


class DoctorNotFound(Exception):
    """The doctor being edited does not exist."""


class DoctorHasSchedules(Exception):
    """The doctor already has schedules, so the department must stay the same."""


DOCTOR_COLUMNS = """
    SELECT d.id, d.name, d.title, d.department_id, dept.name AS department_name,
           (SELECT COUNT(*) FROM schedules AS s WHERE s.doctor_id = d.id) AS schedule_count
    FROM doctors AS d
    JOIN departments AS dept ON dept.id = d.department_id
"""


def like_pattern(keyword):
    """Return a LIKE pattern that matches the keyword literally, or None for no filter."""
    if not keyword:
        return None
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + escaped + "%"


def list_departments(keyword=None):
    pattern = like_pattern(keyword)
    return fetch_all(
        """
        SELECT dept.id, dept.name, COUNT(d.id) AS doctor_count
        FROM departments AS dept
        LEFT JOIN doctors AS d ON d.department_id = dept.id
        WHERE %s IS NULL OR dept.name LIKE %s
        GROUP BY dept.id, dept.name
        ORDER BY dept.id
        """,
        (pattern, pattern),
    )


def get_department(department_id):
    rows = fetch_all("SELECT id, name FROM departments WHERE id = %s", (department_id,))
    return rows[0] if rows else None


def create_department(name):
    with get_db().cursor() as cursor:
        cursor.execute("INSERT INTO departments (name) VALUES (%s)", (name,))
        return cursor.lastrowid


def rename_department(department_id, name):
    with get_db().cursor() as cursor:
        cursor.execute("UPDATE departments SET name = %s WHERE id = %s", (name, department_id))


def list_doctors(department_id=None, keyword=None):
    pattern = like_pattern(keyword)
    return fetch_all(
        DOCTOR_COLUMNS
        + """
        WHERE (%s IS NULL OR d.department_id = %s)
          AND (%s IS NULL OR d.name LIKE %s)
        ORDER BY dept.id, d.id
        """,
        (department_id, department_id, pattern, pattern),
    )


def get_doctor(doctor_id):
    rows = fetch_all(DOCTOR_COLUMNS + " WHERE d.id = %s", (doctor_id,))
    return rows[0] if rows else None


def create_doctor(name, title, department_id):
    with get_db().cursor() as cursor:
        cursor.execute(
            "INSERT INTO doctors (name, title, department_id) VALUES (%s, %s, %s)",
            (name, title, department_id),
        )
        return cursor.lastrowid


def update_doctor(doctor_id, name, title, department_id):
    """Save a doctor; the department may change only while the doctor has no schedules."""
    connection = get_db()
    connection.start_transaction()
    try:
        with connection.cursor() as cursor:
            # Locking the doctor row makes a concurrent new schedule for this doctor wait
            # (its foreign key check needs the same row), so the check below stays true.
            cursor.execute(
                "SELECT department_id FROM doctors WHERE id = %s FOR UPDATE", (doctor_id,)
            )
            rows = cursor.fetchall()
            if not rows:
                raise DoctorNotFound
            if rows[0][0] != department_id:
                cursor.execute(
                    "SELECT 1 FROM schedules WHERE doctor_id = %s LIMIT 1 FOR SHARE",
                    (doctor_id,),
                )
                if cursor.fetchall():
                    raise DoctorHasSchedules
            cursor.execute(
                "UPDATE doctors SET name = %s, title = %s, department_id = %s WHERE id = %s",
                (name, title, department_id, doctor_id),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
