from contextlib import contextmanager
from uuid import uuid4

import click
import mysql.connector
from flask import current_app, g
from flask.cli import with_appcontext

from .audit import write_audit
from .migration import prepare_database
from .settings import rule


MAX_REMAINING_SLOTS = 2_147_483_647


def masked_identity(column):
    return f"""CASE WHEN CHAR_LENGTH({column}) = 18
        THEN CONCAT('**************', RIGHT({column}, 4))
        ELSE '******************' END AS masked_identity_number"""


MASKED_PATIENT_IDENTITY = masked_identity("p.identity_number")


def masked_phone(column):
    return f"""CASE WHEN CHAR_LENGTH({column}) >= 8
        THEN CONCAT(LEFT({column}, 3), '****', RIGHT({column}, 4))
        WHEN {column} IS NOT NULL THEN '****' END AS masked_phone"""


class ScheduleLocked(Exception):
    """A registration protects the identity of the schedule."""


class ScheduleOverlap(Exception):
    """A legacy all-day schedule overlaps the proposed schedule."""


class ScheduleHasConsultation(Exception):
    """Suspension must wait for the consultations already in progress."""


class PatientBookingFrozen(Exception):
    """An online booking was attempted while a patient was frozen."""


class RegistrationClosed(Exception):
    """A closed registration cannot transition again."""


class SlotLimitExceeded(Exception):
    """The slot count would exceed the database limit."""


@contextmanager
def transaction():
    connection = get_db()
    connection.start_transaction()
    try:
        with connection.cursor(dictionary=True) as cursor:
            yield cursor
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def fetch_one(sql, parameters=()):
    rows = fetch_all(sql, parameters)
    return rows[0] if rows else None


class ScheduleUnavailable(Exception):
    """The selected schedule has no bookable slots."""


class RegistrationNotFound(Exception):
    """The registration id does not exist."""


class UnverifiedPatientLimit(Exception):
    """A patient awaiting verification already has a booked appointment."""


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
        SELECT p.id, p.name, p.verification_status, {MASKED_PATIENT_IDENTITY}, {masked_phone("p.phone_number")},
               EXISTS (SELECT 1 FROM sys_accounts AS a WHERE a.patient_id = p.id) AS has_account
        FROM patients AS p
        WHERE LOCATE(%s, p.name) > 0 OR %s = ''
        ORDER BY p.id
        """,
        (query, query),
    )


def get_patient(patient_id):
    rows = fetch_all(
        f"""
        SELECT p.id, p.name, p.verification_status, {MASKED_PATIENT_IDENTITY}, {masked_phone("p.phone_number")},
               EXISTS (SELECT 1 FROM registrations AS r WHERE r.patient_id = p.id)
                   AS has_registrations,
               EXISTS (SELECT 1 FROM sys_accounts AS a WHERE a.patient_id = p.id) AS has_account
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


def verify_online_patient(patient_id, identity_number, phone_number):
    with transaction() as cursor:
        cursor.execute(
            """
            UPDATE patients SET verification_status = 'verified'
            WHERE id = %s AND verification_status = 'online_unverified'
              AND identity_number = %s AND phone_number = %s
            """,
            (patient_id, identity_number, phone_number),
        )
        if cursor.rowcount == 0:
            return False
        write_audit(cursor, "patient.verify", "patient", patient_id)
        return True


def delete_patient(patient_id):
    with get_db().cursor() as cursor:
        # The registration foreign key also protects against concurrent bookings.
        cursor.execute("DELETE FROM patients WHERE id = %s", (patient_id,))
        return cursor.rowcount


ACTIVE_DOCTOR = """
    st.status = 'active' AND st.staff_category = 'doctor'
    AND st.employment_type NOT IN ('resident', 'intern')
    AND d.can_schedule = TRUE
"""

# Schedule forms store Beijing wall time in DATETIME fields. Use the same
# business clock under any MySQL session time zone, without changing audit time.
BOOKING_NOW = "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 HOUR)"
SCHEDULE_VISIT_CURRENT = f"s.visit_date >= DATE({BOOKING_NOW})"
SCHEDULE_RELEASED = f"(s.release_time IS NULL OR s.release_time <= {BOOKING_NOW})"
SCHEDULE_BEFORE_DEADLINE = f"(s.booking_deadline IS NULL OR s.booking_deadline > {BOOKING_NOW})"
SCHEDULE_WINDOW_OPEN = f"{SCHEDULE_VISIT_CURRENT} AND {SCHEDULE_RELEASED} AND {SCHEDULE_BEFORE_DEADLINE}"
SCHEDULE_DOCTOR_ELIGIBLE = f"({ACTIVE_DOCTOR} AND dept.status = 'active' AND dept.id = st.department_id)"
SCHEDULE_BOOKING_STATUS = f"""
    CASE
        WHEN s.status = 'suspended' THEN 'suspended'
        WHEN s.status <> 'open' THEN 'closed'
        WHEN NOT ({SCHEDULE_VISIT_CURRENT}) THEN 'past'
        WHEN NOT {SCHEDULE_DOCTOR_ELIGIBLE} THEN 'unavailable'
        WHEN NOT {SCHEDULE_BEFORE_DEADLINE} THEN 'deadline'
        WHEN NOT {SCHEDULE_RELEASED} THEN 'waiting'
        WHEN s.remaining_slots = 0 THEN 'sold_out'
        ELSE 'available'
    END AS booking_status
"""


def list_schedules(department_id, doctor_id, *, visit_date=None, include_past=False):
    booking_status_column = f", {SCHEDULE_BOOKING_STATUS}" if include_past else ""
    return fetch_all(
        f"""
        SELECT s.id, s.id AS schedule_id, s.visit_date, s.time_slot, s.remaining_slots,
               s.doctor_id, st.name AS doctor_name, st.title,
               COALESCE(s.registration_fee, d.registration_fee) AS registration_fee,
               dept.id AS department_id, dept.name AS department_name{booking_status_column}
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = s.department_id
        WHERE (%s OR (s.status = 'open' AND {SCHEDULE_DOCTOR_ELIGIBLE} AND {SCHEDULE_WINDOW_OPEN}))
          AND (%s IS NULL OR dept.id = %s)
          AND (%s IS NULL OR d.id = %s)
          AND (%s IS NULL OR s.visit_date = %s)
        ORDER BY s.visit_date, dept.id, d.id, s.time_slot, s.id
        """,
        (include_past, department_id, department_id, doctor_id, doctor_id, visit_date, visit_date),
    )


def list_schedule_doctors(department_id=None, *, include_inactive=False):
    return fetch_all(
        f"""
        SELECT d.id, st.name, st.title, dept.name AS department_name
        FROM doctors AS d
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = st.department_id
        WHERE (%s OR ({ACTIVE_DOCTOR} AND dept.status = 'active' AND dept.id = st.department_id))
          AND (%s IS NULL OR dept.id = %s)
        ORDER BY dept.id, st.name, d.id
        """,
        (include_inactive, department_id, department_id),
    )


def get_schedule(schedule_id):
    return fetch_one(
        f"""
        SELECT s.*,
               st.name AS doctor_name,
               {SCHEDULE_BOOKING_STATUS},
               EXISTS (SELECT 1 FROM registrations AS r
                       WHERE r.schedule_id = s.id AND (r.status <> 'cancelled' OR NOT r.slot_released)) AS has_registrations
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = s.department_id
        WHERE s.id = %s
        """,
        (schedule_id,),
    )


def lock_schedule(cursor, schedule_id):
    cursor.execute("SELECT * FROM schedules WHERE id = %s FOR UPDATE", (schedule_id,))
    return cursor.fetchone()


def eligible_doctor(cursor, doctor_id, department_id=None, *, check_department=True, editing_schedule=False):
    lock = "FOR UPDATE" if editing_schedule else "FOR SHARE"
    cursor.execute(
        f"""
        SELECT st.department_id, d.registration_fee FROM doctors AS d
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = st.department_id
        WHERE d.id = %s AND {ACTIVE_DOCTOR}
          AND (NOT %s OR (dept.status = 'active' AND (%s IS NULL OR dept.id = %s)))
        {lock}
        """,
        (doctor_id, check_department, department_id, department_id),
    )
    doctor = cursor.fetchone()
    if doctor is None:
        raise ScheduleUnavailable
    return doctor


SCHEDULE_DETAIL_FIELDS = ("room", "start_time", "end_time", "registration_fee", "release_time", "booking_deadline")
LOCKED_SCHEDULE_DETAILS = ("start_time", "end_time", "registration_fee")


def check_all_day_overlap(cursor, doctor_id, visit_date, time_slot, *, exclude_id=None):
    cursor.execute("""
        SELECT id FROM schedules WHERE doctor_id = %s AND visit_date = %s
        AND (%s IS NULL OR id <> %s) AND (time_slot = 'FULL' OR %s = 'FULL') LIMIT 1
    """, (doctor_id, visit_date, exclude_id, exclude_id, time_slot))
    if cursor.fetchone():
        raise ScheduleOverlap


def create_schedule(doctor_id, visit_date, remaining_slots, time_slot="FULL", *, details=None):
    with transaction() as cursor:
        doctor = eligible_doctor(cursor, doctor_id, editing_schedule=True)
        check_all_day_overlap(cursor, doctor_id, visit_date, time_slot)
        fields = tuple((details or {}).get(field) for field in SCHEDULE_DETAIL_FIELDS)
        cursor.execute(
            """
            INSERT INTO schedules (doctor_id, visit_date, time_slot, remaining_slots, department_id,
                room, start_time, end_time, registration_fee, release_time, booking_deadline)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (doctor_id, visit_date, time_slot, remaining_slots, doctor["department_id"], *fields),
        )
        return cursor.lastrowid


def update_schedule(schedule_id, doctor_id, visit_date, time_slot="FULL", *, details=None):
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            return False
        changes = {field: value for field, value in (details or {}).items()
                   if field in SCHEDULE_DETAIL_FIELDS and value != schedule[field]}
        moved = (doctor_id, visit_date, time_slot) != (schedule["doctor_id"], schedule["visit_date"], schedule["time_slot"])
        if not moved and not changes:
            return True
        # Booking and cancellation lock the same schedule first. The locking
        # read sees any registration committed while this request was waiting.
        if moved or any(field in changes for field in LOCKED_SCHEDULE_DETAILS):
            cursor.execute("""
                SELECT id FROM registrations WHERE schedule_id = %s
                AND (status <> 'cancelled' OR NOT slot_released) LIMIT 1 FOR SHARE
            """, (schedule_id,))
            if cursor.fetchone():
                raise ScheduleLocked
        if moved:
            doctor = eligible_doctor(cursor, doctor_id, editing_schedule=True)
            check_all_day_overlap(cursor, doctor_id, visit_date, time_slot, exclude_id=schedule_id)
            changes.update(doctor_id=doctor_id, visit_date=visit_date, time_slot=time_slot, department_id=doctor["department_id"])
        assignments = ", ".join(f"{field} = %s" for field in changes)
        cursor.execute(
            f"UPDATE schedules SET {assignments} WHERE id = %s",
            (*changes.values(), schedule_id),
        )
        return True


def adjust_schedule_slots(schedule_id, delta):
    with transaction() as cursor:
        if lock_schedule(cursor, schedule_id) is None:
            return False
        occupied = occupied_slots(cursor, schedule_id)
        cursor.execute(
            """
            UPDATE schedules
            SET total_slots = total_slots + %s, remaining_slots = remaining_slots + %s
            WHERE id = %s AND remaining_slots + %s BETWEEN 0 AND %s
              AND total_slots BETWEEN %s AND %s
            """,
            (delta, delta, schedule_id, delta, MAX_REMAINING_SLOTS - occupied,
             occupied - delta, MAX_REMAINING_SLOTS - delta),
        )
        return cursor.rowcount == 1


def occupied_slots(cursor, schedule_id):
    cursor.execute("SELECT COUNT(*) AS occupied FROM registrations WHERE schedule_id = %s AND slot_released = FALSE", (schedule_id,))
    return cursor.fetchone()["occupied"]


def set_schedule_capacity(schedule_id, total_slots):
    with transaction() as cursor:
        if lock_schedule(cursor, schedule_id) is None:
            raise ScheduleUnavailable
        occupied = occupied_slots(cursor, schedule_id)
        if not occupied <= total_slots <= MAX_REMAINING_SLOTS:
            raise SlotLimitExceeded
        cursor.execute("UPDATE schedules SET total_slots = %s, remaining_slots = %s WHERE id = %s",
                       (total_slots, total_slots - occupied, schedule_id))


def suspend_schedule(schedule_id, actor_id, reason):
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            raise ScheduleUnavailable
        if schedule["status"] == "suspended":
            return 0
        cursor.execute("""
            SELECT id FROM registrations WHERE schedule_id = %s AND
            (status = 'in_consultation' OR (status = 'checked_in' AND consult_started_at IS NOT NULL)) LIMIT 1
        """, (schedule_id,))
        if cursor.fetchone():
            raise ScheduleHasConsultation
        cursor.execute("""
            INSERT INTO patient_notifications (patient_id, registration_id, event_type)
            SELECT patient_id, id, 'schedule.suspended' FROM registrations
            WHERE schedule_id = %s AND status IN ('booked', 'checked_in')
        """, (schedule_id,))
        cursor.execute("""
            INSERT INTO registration_events (registration_id, event_type, from_status, to_status, actor_account_id, reason)
            SELECT id, 'schedule.suspended', status, 'cancelled', %s, %s FROM registrations
            WHERE schedule_id = %s AND status IN ('booked', 'checked_in')
        """, (actor_id, reason, schedule_id))
        cursor.execute("""
            UPDATE registrations SET status = 'cancelled', cancelled_by = %s, cancel_reason = %s,
                cancelled_by_reason = 'suspended',
                cancelled_at = UTC_TIMESTAMP(), cancelled_doctor_id = %s, cancelled_department_id = %s,
                cancelled_visit_date = %s, cancelled_time_slot = %s
            WHERE schedule_id = %s AND status IN ('booked', 'checked_in')
        """, (actor_id, reason, schedule["doctor_id"], schedule["department_id"], schedule["visit_date"],
              schedule["time_slot"], schedule_id))
        cancelled = cursor.rowcount
        cursor.execute("UPDATE schedules SET status = 'suspended', suspend_reason = %s WHERE id = %s", (reason, schedule_id))
        write_audit(cursor, "schedule.suspend", "schedule", schedule_id, details={"cancelled_count": cancelled})
        return cancelled


def create_registration(patient_id, schedule_id, *, online=False):
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None or schedule["status"] != "open":
            raise ScheduleUnavailable
        doctor = eligible_doctor(cursor, schedule["doctor_id"], schedule["department_id"])
        # Different schedules do not share a row lock. This patient lock serializes
        # the verification check and limit across any schedules they try to book.
        cursor.execute("""
            SELECT verification_status, CASE WHEN booking_banned_until > CURRENT_TIMESTAMP THEN booking_banned_until END AS frozen_until
            FROM patients WHERE id = %s FOR UPDATE
        """, (patient_id,))
        patient = cursor.fetchone()
        if online and patient and patient["frozen_until"]:
            raise PatientBookingFrozen(patient["frozen_until"])
        if patient and patient["verification_status"] == "online_unverified":
            limit = rule("booking.max_unverified_active")
            cursor.execute(
                """
                SELECT id FROM registrations WHERE patient_id = %s
                  AND status IN ('booked', 'checked_in', 'in_consultation', 'pending_pay')
                LIMIT %s FOR SHARE
                """,
                (patient_id, limit),
            )
            if len(cursor.fetchall()) >= limit:
                raise UnverifiedPatientLimit
        cursor.execute(
            f"""
            UPDATE schedules AS s SET remaining_slots = remaining_slots - 1
            WHERE s.id = %s AND s.remaining_slots > 0 AND {SCHEDULE_WINDOW_OPEN}
            """,
            (schedule_id,),
        )
        if cursor.rowcount != 1:
            raise ScheduleUnavailable
        cursor.execute(
            "INSERT INTO registrations (patient_id, schedule_id, actual_fee) VALUES (%s, %s, %s)",
            (patient_id, schedule_id, schedule["registration_fee"] if schedule["registration_fee"] is not None else doctor["registration_fee"]),
        )
        return cursor.lastrowid


def cancel_registration(registration_id):
    registration = fetch_one("SELECT schedule_id FROM registrations WHERE id = %s", (registration_id,))
    if registration is None:
        raise RegistrationNotFound
    schedule_id = registration["schedule_id"]
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        cursor.execute(
            """
            UPDATE registrations AS r SET r.status = 'cancelled', r.slot_released = TRUE,
                r.cancelled_by_reason = 'counter',
                r.cancelled_at = UTC_TIMESTAMP(), r.cancelled_by = %s,
                r.cancelled_doctor_id = %s, r.cancelled_department_id = %s,
                r.cancelled_visit_date = %s, r.cancelled_time_slot = %s
            WHERE r.id = %s AND r.status = 'booked'
              AND NOT EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id)
            """,
            ((g.get("account") or {}).get("id"), schedule["doctor_id"], schedule["department_id"], schedule["visit_date"],
             schedule["time_slot"], registration_id),
        )
        if cursor.rowcount != 1:
            raise RegistrationClosed
        if schedule["remaining_slots"] >= MAX_REMAINING_SLOTS:
            raise SlotLimitExceeded
        cursor.execute("UPDATE schedules SET remaining_slots = remaining_slots + 1 WHERE id = %s", (schedule_id,))
        write_audit(cursor, "registration.cancel", "registration", registration_id, details={"slot_released": True})


REGISTRATION_COLUMNS = f"""
    r.id, r.registered_at, r.status, r.actual_fee,
    p.id AS patient_id, p.name AS patient_name, {MASKED_PATIENT_IDENTITY},
    s.id AS schedule_id, COALESCE(r.cancelled_visit_date, s.visit_date) AS visit_date,
    COALESCE(r.cancelled_time_slot, s.time_slot) AS time_slot,
    doc.id AS doctor_id, st.name AS doctor_name, st.title,
    dept.id AS department_id, dept.name AS department_name,
    EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id) AS has_record
"""

REGISTRATION_JOINS = """
    FROM registrations AS r
    JOIN patients AS p ON p.id = r.patient_id
    JOIN schedules AS s ON s.id = r.schedule_id
    JOIN doctors AS doc ON doc.id = COALESCE(r.cancelled_doctor_id, s.doctor_id)
    JOIN staff AS st ON st.id = doc.staff_id
    JOIN departments AS dept ON dept.id = COALESCE(r.cancelled_department_id, s.department_id)
"""


def get_registration(registration_id, *, doctor_id=None, patient_id=None):
    return fetch_one(
        "SELECT" + REGISTRATION_COLUMNS + REGISTRATION_JOINS
        + " WHERE r.id = %s AND (%s IS NULL OR doc.id = %s) AND (%s IS NULL OR r.patient_id = %s)",
        (registration_id, doctor_id, doctor_id, patient_id, patient_id),
    )


def list_registrations(status=None, *, patient_id=None):
    return fetch_all(
        "SELECT" + REGISTRATION_COLUMNS + REGISTRATION_JOINS
        + " WHERE (%s IS NULL OR r.status = %s) AND (%s IS NULL OR r.patient_id = %s) ORDER BY r.id DESC",
        (status, status, patient_id, patient_id),
    )


def get_medical_record(registration_id, *, confirmed_only=False):
    return fetch_one(
        """
        SELECT m.id, m.diagnosis, m.prescription, m.registration_id, m.doctor_id,
               st.name AS attending_doctor
        FROM medical_records AS m
        LEFT JOIN doctors AS d ON d.id = m.doctor_id
        LEFT JOIN staff AS st ON st.id = d.staff_id
        WHERE m.registration_id = %s AND (NOT %s OR m.status = 'confirmed')
        """,
        (registration_id, confirmed_only),
    )


def list_medical_records(registration_id=None, patient_name=None, *, doctor_id, limit=100):
    return fetch_all(
        """
        SELECT m.id, m.diagnosis, m.prescription, m.registration_id, r.registered_at,
               r.status, p.name AS patient_name, s.visit_date, st.name AS doctor_name,
               st.title, dept.name AS department_name
        """ + REGISTRATION_JOINS + """
        JOIN medical_records AS m ON m.registration_id = r.id
        WHERE s.doctor_id = %s AND (m.doctor_id = %s OR m.doctor_id IS NULL)
          AND (%s IS NULL OR m.registration_id = %s)
          AND (%s IS NULL OR INSTR(p.name, %s) > 0)
        ORDER BY m.id DESC LIMIT %s
        """,
        (doctor_id, doctor_id, registration_id, registration_id, patient_name, patient_name, limit),
    )


def list_registrations_without_record(*, doctor_id, limit=20):
    pending = """
        WHERE s.doctor_id = %s AND r.status = 'booked'
          AND NOT EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id)
    """
    rows = fetch_all(
        "SELECT" + REGISTRATION_COLUMNS + REGISTRATION_JOINS + pending
        + " ORDER BY s.visit_date DESC, r.id DESC LIMIT %s",
        (doctor_id, limit),
    )
    total = fetch_one("SELECT COUNT(*) AS total" + REGISTRATION_JOINS + pending, (doctor_id,))
    return rows, total["total"]


def create_medical_record(registration_id, diagnosis, prescription, *, doctor_id):
    with transaction() as cursor:
        # Effective registrations prevent a reassignment of their schedule.
        # Read schedule ownership under the same lock order as cancellation.
        cursor.execute("SELECT schedule_id FROM registrations WHERE id = %s", (registration_id,))
        registration = cursor.fetchone()
        if registration is None:
            raise RegistrationNotFound
        schedule = lock_schedule(cursor, registration["schedule_id"])
        if schedule["doctor_id"] != doctor_id:
            raise RegistrationNotFound
        cursor.execute("""
            SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id
            WHERE d.id = %s AND d.can_sign_record AND st.status = 'active'
              AND st.staff_category = 'doctor' AND st.employment_type NOT IN ('resident', 'intern')
            FOR SHARE
        """, (doctor_id,))
        if cursor.fetchone() is None:
            raise ScheduleUnavailable
        cursor.execute("SELECT status FROM registrations WHERE id = %s FOR UPDATE", (registration_id,))
        status = cursor.fetchone()["status"]
        cursor.execute("SELECT id FROM medical_records WHERE registration_id = %s FOR SHARE", (registration_id,))
        if cursor.fetchone():
            raise DuplicateMedicalRecord
        if status != "booked":
            raise RegistrationClosed
        cursor.execute(
            """
            INSERT INTO medical_records (diagnosis, prescription, registration_id, doctor_id, confirmed_by, confirmed_at)
            VALUES (%s, %s, %s, %s, %s, UTC_TIMESTAMP())
            """,
            (diagnosis, prescription, registration_id, doctor_id, (g.get("account") or {}).get("id")),
        )
        record_id = cursor.lastrowid
        cursor.execute("UPDATE registrations SET status = 'completed', completed_at = UTC_TIMESTAMP() WHERE id = %s", (registration_id,))
        write_audit(cursor, "record.confirm", "medical_record", record_id, details={"registration_id": registration_id})
        return record_id


@click.command("init-db")
@click.option("--seed", is_flag=True, help="Load the course demo data.")
@with_appcontext
def init_db_command(seed):
    try:
        prepare_database(get_db(), seed=seed)
    except (mysql.connector.Error, RuntimeError) as error:
        raise click.ClickException(str(error)) from error
    click.echo("Database tables and demo data are ready." if seed else "Database tables are ready.")


class DoctorNotFound(Exception):
    """The doctor being edited does not exist."""


class DoctorHasSchedules(Exception):
    """The doctor already has schedules, so the department must stay the same."""


DOCTOR_COLUMNS = """
    SELECT d.id, d.staff_id, st.staff_no, st.name, st.title, st.department_id, st.status,
           d.registration_fee, d.license_no, d.can_schedule, dept.name AS department_name,
           a.id AS account_id, a.username, a.role AS account_role, a.account_status,
           (SELECT COUNT(*) FROM schedules AS s WHERE s.doctor_id = d.id) AS schedule_count
    FROM doctors AS d
    JOIN staff AS st ON st.id = d.staff_id
    JOIN departments AS dept ON dept.id = st.department_id
    LEFT JOIN sys_accounts AS a ON a.staff_id = st.id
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
        SELECT dept.id, dept.name, dept.dept_category, dept.status, COUNT(d.id) AS doctor_count
        FROM departments AS dept
        LEFT JOIN staff AS st ON st.department_id = dept.id
        LEFT JOIN doctors AS d ON d.staff_id = st.id
        WHERE %s IS NULL OR dept.name LIKE %s
        GROUP BY dept.id, dept.name
        ORDER BY dept.id
        """,
        (pattern, pattern),
    )


def get_department(department_id):
    rows = fetch_all("SELECT id, name, dept_category, status FROM departments WHERE id = %s", (department_id,))
    return rows[0] if rows else None


def create_department(name, category="clinical", status="active"):
    with get_db().cursor() as cursor:
        cursor.execute(
            "INSERT INTO departments (name, dept_category, status) VALUES (%s, %s, %s)",
            (name, category, status),
        )
        return cursor.lastrowid


def update_department(department_id, name, category, status):
    with get_db().cursor() as cursor:
        cursor.execute(
            "UPDATE departments SET name = %s, dept_category = %s, status = %s WHERE id = %s",
            (name, category, status, department_id),
        )


def list_doctors(department_id=None, keyword=None):
    pattern = like_pattern(keyword)
    return fetch_all(
        DOCTOR_COLUMNS
        + """
        WHERE (%s IS NULL OR st.department_id = %s)
          AND (%s IS NULL OR st.name LIKE %s)
        ORDER BY dept.id, d.id
        """,
        (department_id, department_id, pattern, pattern),
    )


def get_doctor(doctor_id):
    rows = fetch_all(DOCTOR_COLUMNS + " WHERE d.id = %s", (doctor_id,))
    return rows[0] if rows else None


def insert_doctor(cursor, name, title, department_id, *, fee=0, license_no=None, staff_no=None):
    cursor.execute(
        """
        INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type)
        VALUES (%s, %s, %s, %s, 'doctor', 'contract')
        """,
        (staff_no or uuid4().hex, name, title, department_id),
    )
    staff_id = cursor.lastrowid
    cursor.execute(
        "INSERT INTO doctors (staff_id, registration_fee, license_no) VALUES (%s, %s, %s)",
        (staff_id, fee, license_no),
    )
    return cursor.lastrowid, staff_id


def create_doctor(name, title, department_id, *, fee=0, license_no=None, staff_no=None):
    with transaction() as cursor:
        doctor_id, _ = insert_doctor(
            cursor, name, title, department_id, fee=fee, license_no=license_no, staff_no=staff_no,
        )
        return doctor_id


def update_doctor(doctor_id, name, title, department_id, *, fee=0, license_no=None):
    with transaction() as cursor:
        cursor.execute(
            """
            SELECT d.staff_id, st.department_id FROM doctors AS d
            JOIN staff AS st ON st.id = d.staff_id WHERE d.id = %s FOR UPDATE
            """,
            (doctor_id,),
        )
        doctor = cursor.fetchone()
        if doctor is None:
            raise DoctorNotFound
        if doctor["department_id"] != department_id:
            cursor.execute("SELECT 1 FROM schedules WHERE doctor_id = %s LIMIT 1", (doctor_id,))
            if cursor.fetchone():
                raise DoctorHasSchedules
        cursor.execute(
            "UPDATE staff SET name = %s, title = %s, department_id = %s WHERE id = %s",
            (name, title, department_id, doctor["staff_id"]),
        )
        cursor.execute(
            "UPDATE doctors SET registration_fee = %s, license_no = %s WHERE id = %s",
            (fee, license_no, doctor_id),
        )
