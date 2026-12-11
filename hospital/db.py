import secrets
from contextlib import contextmanager
from datetime import datetime, time, timedelta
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


class ConsultationNotStarted(Exception):
    """The doctor has not started the consultation for this registration."""


class SigningNotAllowed(Exception):
    """The doctor does not hold the medical-record signing right."""


class RecordNotConfirmed(Exception):
    """Only a confirmed record may be shown to the patient or revised."""


class RevisionReasonRequired(Exception):
    """A revision must carry a reason for the audit trail."""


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

# 规培生/实习生没有独立处方权；签署病历还受 can_sign_record 单独控制。
SIGNING_DOCTOR = """
    st.status = 'active' AND st.staff_category = 'doctor'
    AND st.employment_type NOT IN ('resident', 'intern')
    AND d.can_sign_record = TRUE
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
        enforce_booking_limits(cursor, patient_id, schedule, datetime.now())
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
        checkin_code = new_checkin_code(cursor)
        cursor.execute(
            """
            INSERT INTO registrations (patient_id, schedule_id, actual_fee, checkin_code)
            VALUES (%s, %s, %s, %s)
            """,
            (patient_id, schedule_id,
             schedule["registration_fee"] if schedule["registration_fee"] is not None else doctor["registration_fee"],
             checkin_code),
        )
        return cursor.lastrowid


# ---------------------------------------------------------------- Z2–Z5：放号、限号、签到、停诊、结算

BOOK_AHEAD_DAYS = 14   # 放号天数，与 settings 的 booking.advance_days 默认值一致
TIME_SLOT_START = {"AM": time(8, 0), "PM": time(13, 0), "FULL": time(8, 0)}
TIME_SLOT_END = {"AM": time(12, 0), "PM": time(17, 0), "FULL": time(17, 0)}
CHECKIN_OPEN_MINUTES = 120
NO_SHOW_WINDOW_DAYS = 90
NO_SHOW_LIMIT = 2
FREEZE_DAYS = 7
REFUND_COOLDOWN_DAYS = 7
REFUND_LIMIT_IN_COOLDOWN = 3
REFUND_DEADLINE_HOURS = 2
CHECKIN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class CheckinWindowClosed(Exception):
    """Outside the check-in window."""


class BookingWindowClosed(Exception):
    """The schedule is not open for booking right now."""


class InvalidTransition(Exception):
    """The registration is not in a state that allows this operation."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class BookingLimitExceeded(Exception):
    """A patient-level booking limit blocks this registration."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def schedule_start(schedule):
    start = TIME_SLOT_START.get(schedule["time_slot"], time(8, 0))
    if schedule.get("start_time"):
        start = schedule["start_time"]
    return datetime.combine(schedule["visit_date"], start)


def schedule_end(schedule):
    end = TIME_SLOT_END.get(schedule["time_slot"], time(17, 0))
    if schedule.get("end_time"):
        end = schedule["end_time"]
    return datetime.combine(schedule["visit_date"], end)


def new_checkin_code(cursor):
    for _ in range(5):
        code = "".join(secrets.choice(CHECKIN_CODE_ALPHABET) for _ in range(12))
        cursor.execute("SELECT 1 FROM registrations WHERE checkin_code = %s", (code,))
        if cursor.fetchone() is None:
            return code
    raise RuntimeError("核销码生成失败，请重试。")


def booking_window_error(now, schedule):
    if schedule["visit_date"] < now.date():
        return "该排班已过期，请选择今天或之后的排班。"
    deadline = schedule.get("booking_deadline")
    if deadline and now > deadline:
        return "该排班已停止挂号，请选择其他排班。"
    if now >= schedule_start(schedule) - timedelta(hours=REFUND_DEADLINE_HOURS):
        return f"开诊前 {REFUND_DEADLINE_HOURS} 小时停止挂号，请选择更晚的排班。"
    return None


def enforce_booking_limits(cursor, patient_id, schedule, now):
    cursor.execute(
        """
        SELECT
            SUM(s.visit_date = %s AND s.department_id = %s) AS same_day_dept,
            SUM(s.visit_date = %s AND s.time_slot = %s) AS same_day_slot
        FROM registrations AS r
        JOIN schedules AS s ON s.id = r.schedule_id
        WHERE r.patient_id = %s
          AND r.status NOT IN ('cancelled', 'no_show')
          AND r.schedule_id <> %s
        """,
        (schedule["visit_date"], schedule["department_id"],
         schedule["visit_date"], schedule["time_slot"],
         patient_id, schedule["id"]),
    )
    counts = cursor.fetchone() or {}
    if counts.get("same_day_dept"):
        raise BookingLimitExceeded("LIMIT_DAY_DEPT", "同一患者同一天在同一科室只能预约 1 个号。")
    if (counts.get("same_day_slot") or 0) >= 2:
        raise BookingLimitExceeded("LIMIT_SLOT", "同一患者同一就诊日的同一时段最多预约 2 个号。")

    cursor.execute(
        """
        SELECT COUNT(*) AS refunds FROM registrations
        WHERE patient_id = %s AND status = 'cancelled'
          AND COALESCE(cancelled_by_reason, 'user') <> 'suspended'
          AND registered_at >= %s
        """,
        (patient_id, now - timedelta(days=REFUND_COOLDOWN_DAYS)),
    )
    if ((cursor.fetchone() or {}).get("refunds") or 0) >= REFUND_LIMIT_IN_COOLDOWN:
        raise BookingLimitExceeded(
            "LIMIT_REFUND_COOLDOWN",
            f"{REFUND_COOLDOWN_DAYS} 天内退号达到 {REFUND_LIMIT_IN_COOLDOWN} 次，请到医院窗口办理。",
        )


def _load_registration_for_update(cursor, registration_id):
    cursor.execute(
        """
        SELECT id, patient_id, schedule_id, status, queue_no, checkin_code
        FROM registrations WHERE id = %s FOR UPDATE
        """,
        (registration_id,),
    )
    return cursor.fetchone()


def _next_queue_no(cursor, schedule_id):
    cursor.execute(
        "SELECT COALESCE(MAX(queue_no), 0) + 1 AS next_no FROM registrations WHERE schedule_id = %s",
        (schedule_id,),
    )
    return cursor.fetchone()["next_no"]


def check_in(registration_id, actor_id=None, *, patient_id=None, now=None):
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute("SELECT schedule_id FROM registrations WHERE id = %s", (registration_id,))
        head = cursor.fetchone()
        if head is None:
            raise RegistrationNotFound
        schedule = lock_schedule(cursor, head["schedule_id"])
        if schedule is None:
            raise RegistrationNotFound
        registration = _load_registration_for_update(cursor, registration_id)
        if patient_id is not None and registration["patient_id"] != patient_id:
            raise InvalidTransition("NOT_OWNER", "只能为本人签到。")
        if registration["status"] == "checked_in":
            return {"queue_no": registration["queue_no"], "already_checked_in": True}
        if registration["status"] != "booked":
            raise InvalidTransition("NOT_BOOKED", "该挂号当前状态不能签到。")
        if now < schedule_start(schedule) - timedelta(minutes=CHECKIN_OPEN_MINUTES):
            raise CheckinWindowClosed("未到签到时间：开诊前 120 分钟才可签到。")
        if now > schedule_end(schedule):
            raise CheckinWindowClosed("签到时间已过，请到医院窗口处理。")
        cursor.execute("SELECT verification_status FROM patients WHERE id = %s",
                       (registration["patient_id"],))
        if (cursor.fetchone() or {}).get("verification_status") != "verified":
            raise InvalidTransition("WRONG_VERIFICATION", "未完成实名核验，暂不能签到。")
        queue_no = _next_queue_no(cursor, schedule["id"])
        cursor.execute(
            """
            UPDATE registrations
            SET status = 'checked_in', checked_in_at = %s, queue_no = %s,
                status_changed_at = %s, status_changed_by = %s
            WHERE id = %s AND status = 'booked'
            """,
            (now, queue_no, now, actor_id, registration_id),
        )
        if cursor.rowcount != 1:
            raise InvalidTransition("NOT_BOOKED", "该挂号当前状态不能签到。")
        return {"queue_no": queue_no, "already_checked_in": False}


def mark_missed(registration_id, actor_id=None, *, doctor_id=None, now=None):
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            SELECT r.schedule_id, s.doctor_id
            FROM registrations AS r JOIN schedules AS s ON s.id = r.schedule_id
            WHERE r.id = %s
            """,
            (registration_id,),
        )
        head = cursor.fetchone()
        if head is None:
            raise RegistrationNotFound
        if doctor_id is not None and head["doctor_id"] != doctor_id:
            raise InvalidTransition("NOT_OWNER", "只能操作本人排班下的挂号。")
        lock_schedule(cursor, head["schedule_id"])
        cursor.execute(
            """
            UPDATE registrations
            SET status = 'missed', missed_at = %s, status_changed_at = %s, status_changed_by = %s,
                is_missed_call = TRUE, missed_call_count = missed_call_count + 1
            WHERE id = %s AND status = 'checked_in'
            """,
            (now, now, actor_id, registration_id),
        )
        if cursor.rowcount != 1:
            raise InvalidTransition("NOT_CHECKED_IN", "只有已签到的挂号可以标记过号。")
        return {"status": "missed"}


def recheck(registration_id, actor_id=None, *, doctor_id=None, now=None):
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            SELECT r.schedule_id, s.doctor_id
            FROM registrations AS r JOIN schedules AS s ON s.id = r.schedule_id
            WHERE r.id = %s
            """,
            (registration_id,),
        )
        head = cursor.fetchone()
        if head is None:
            raise RegistrationNotFound
        if doctor_id is not None and head["doctor_id"] != doctor_id:
            raise InvalidTransition("NOT_OWNER", "只能操作本人排班下的挂号。")
        schedule = lock_schedule(cursor, head["schedule_id"])
        if schedule is None:
            raise RegistrationNotFound
        if now > schedule_end(schedule):
            raise CheckinWindowClosed("该排班已结束，不能复签。")
        queue_no = _next_queue_no(cursor, schedule["id"])
        cursor.execute(
            """
            UPDATE registrations
            SET status = 'checked_in', queue_no = %s, checked_in_at = %s,
                status_changed_at = %s, status_changed_by = %s
            WHERE id = %s AND status = 'missed'
            """,
            (queue_no, now, now, actor_id, registration_id),
        )
        if cursor.rowcount != 1:
            raise InvalidTransition("NOT_MISSED", "只有过号的挂号可以复签。")
        return {"queue_no": queue_no, "status": "checked_in"}


def settle_no_show(now=None):
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            SELECT r.id, r.patient_id FROM registrations AS r
            JOIN schedules AS s ON s.id = r.schedule_id
            WHERE r.status IN ('booked', 'missed')
              AND TIMESTAMP(s.visit_date,
                    CASE s.time_slot WHEN 'AM' THEN '12:00:00'
                                     WHEN 'PM' THEN '17:00:00' ELSE '17:00:00' END) < %s
            """,
            (now,),
        )
        rows = cursor.fetchall()
        for row in rows:
            cursor.execute(
                """
                UPDATE registrations
                SET status = 'no_show', no_show_at = %s, status_changed_at = %s
                WHERE id = %s AND status IN ('booked', 'missed')
                """,
                (now, now, row["id"]),
            )
            cursor.execute(
                "UPDATE patients SET no_show_count = no_show_count + 1 WHERE id = %s",
                (row["patient_id"],),
            )
        for patient_id in {row["patient_id"] for row in rows}:
            cursor.execute(
                """
                UPDATE patients SET booking_banned_until = %s
                WHERE id = %s AND no_show_count >= %s
                """,
                (now + timedelta(days=FREEZE_DAYS), patient_id, NO_SHOW_LIMIT),
            )
        return len(rows)


def freeze_status(patient_id, now=None):
    now = now or datetime.now()
    row = fetch_one(
        "SELECT no_show_count, booking_banned_until, unfrozen_at FROM patients WHERE id = %s",
        (patient_id,),
    )
    if row is None:
        raise RegistrationNotFound
    banned = row["booking_banned_until"]
    return {
        "frozen": bool(banned and banned > now),
        "no_shows": row["no_show_count"],
        "frozen_until": banned if banned and banned > now else None,
        "unfrozen_at": row["unfrozen_at"],
    }


def unfreeze_patient(patient_id, actor_id=None, reason=None):
    reason = (reason or "").strip()
    if not reason:
        raise InvalidTransition("REASON_REQUIRED", "解封必须填写原因。")
    now = datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            UPDATE patients
            SET booking_banned_until = NULL, no_show_count = 0,
                unfrozen_at = %s, unfrozen_by = %s, unfreeze_reason = %s
            WHERE id = %s
            """,
            (now, actor_id, reason[:200], patient_id),
        )
        if cursor.rowcount != 1:
            raise RegistrationNotFound
        write_audit(cursor, "patient.unfreeze", "patient", patient_id,
                    details={"reason": reason[:200]})
    return {"patient_id": patient_id, "unfrozen_at": now.isoformat(sep=" ", timespec="seconds")}


def cancel_registration(registration_id, actor_id=None, reason=None, *,
                        channel="counter", patient_id=None, now=None):
    now = now or datetime.now()
    registration = fetch_one(
        "SELECT schedule_id, patient_id FROM registrations WHERE id = %s", (registration_id,)
    )
    if registration is None:
        raise RegistrationNotFound
    if patient_id is not None and registration["patient_id"] != patient_id:
        raise InvalidTransition("NOT_OWNER", "只能为自己的挂号办理退号。")
    schedule_id = registration["schedule_id"]
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            raise RegistrationNotFound
        if channel == "counter":
            reason = (reason or "").strip()
            if not reason:
                raise InvalidTransition("REASON_REQUIRED", "窗口代退必须填写退号原因。")
            reason = reason[:200]
            cancellation = "counter"
        else:
            reason = "患者自助退号"
            cancellation = "user"
            if now >= schedule_start(schedule) - timedelta(hours=REFUND_DEADLINE_HOURS):
                raise InvalidTransition(
                    "REFUND_DEADLINE_PASSED",
                    f"线上退号需在开诊前 {REFUND_DEADLINE_HOURS} 小时办理，已超过截止时间。",
                )
            if schedule["visit_date"] <= now.date():
                raise InvalidTransition(
                    "SAME_DAY_ONLINE", "当日号不支持线上退号，请到挂号窗口办理。"
                )
        cursor.execute(
            """
            UPDATE registrations AS r SET r.status = 'cancelled', r.slot_released = TRUE,
                r.cancelled_by_reason = %s, r.cancel_reason = %s,
                r.status_changed_at = NOW(), r.status_changed_by = %s,
                r.cancelled_at = UTC_TIMESTAMP(), r.cancelled_by = %s,
                r.cancelled_doctor_id = %s, r.cancelled_department_id = %s,
                r.cancelled_visit_date = %s, r.cancelled_time_slot = %s
            WHERE r.id = %s AND r.status = 'booked'
              AND NOT EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id)
            """,
            (cancellation, reason, actor_id, actor_id, schedule["doctor_id"], schedule["department_id"],
             schedule["visit_date"], schedule["time_slot"], registration_id),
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
    r.cancelled_by_reason, r.queue_no, r.checkin_code,
    r.consult_started_at, r.confirm_doctor_id,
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


MEDICAL_RECORD_COLUMNS = """
    m.id, m.diagnosis, m.prescription, m.registration_id, m.doctor_id,
    m.status AS record_status, m.version, m.confirmed_at, m.revision_reason, m.updated_at,
    st.name AS attending_doctor
"""

MEDICAL_RECORD_JOINS = """
    FROM medical_records AS m
    LEFT JOIN doctors AS d ON d.id = m.doctor_id
    LEFT JOIN staff AS st ON st.id = d.staff_id
"""


def get_medical_record(registration_id, *, confirmed_only=False):
    return fetch_one(
        "SELECT" + MEDICAL_RECORD_COLUMNS + MEDICAL_RECORD_JOINS
        + " WHERE m.registration_id = %s AND (NOT %s OR m.status = 'confirmed')",
        (registration_id, confirmed_only),
    )


def list_medical_records(registration_id=None, patient_name=None, *, doctor_id, limit=100):
    return fetch_all(
        """
        SELECT m.id, m.diagnosis, m.prescription, m.registration_id, r.registered_at,
               r.status, m.status AS record_status, m.version,
               p.name AS patient_name, s.visit_date, st.name AS doctor_name,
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


def list_doctor_queue(doctor_id, *, limit=50):
    """Checked-in patients of this doctor's own schedules, ordered by queue number.

    ``missed`` patients stay in the list at the end so the doctor can call them back
    after the live queue without blocking the next patient.
    """
    where = """
        WHERE s.doctor_id = %s AND r.status IN ('checked_in', 'missed')
    """
    columns = """
        r.id, r.status, r.queue_no, r.checked_in_at, r.missed_at, r.consult_started_at,
        p.id AS patient_id, p.name AS patient_name, """ + MASKED_PATIENT_IDENTITY + """,
        s.visit_date, s.time_slot, dept.name AS department_name,
        EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id) AS has_record
    """
    joins = """
        FROM registrations AS r
        JOIN patients AS p ON p.id = r.patient_id
        JOIN schedules AS s ON s.id = r.schedule_id
        JOIN departments AS dept ON dept.id = s.department_id
    """
    order = """
        ORDER BY (r.status = 'missed') ASC,
                 CASE WHEN r.queue_no IS NULL THEN 4294967295 ELSE r.queue_no END ASC,
                 r.id ASC
        LIMIT %s
    """
    return fetch_all("SELECT" + columns + joins + where + order, (doctor_id, limit))


def signing_doctor(cursor, doctor_id):
    cursor.execute(
        f"""
        SELECT d.id FROM doctors AS d
        JOIN staff AS st ON st.id = d.staff_id
        WHERE d.id = %s AND {SIGNING_DOCTOR} FOR SHARE
        """,
        (doctor_id,),
    )
    if cursor.fetchone() is None:
        raise SigningNotAllowed


def _record_context(cursor, registration_id, doctor_id):
    """Lock the schedule first, then the registration, following §4.1 of the contract."""
    cursor.execute("SELECT schedule_id FROM registrations WHERE id = %s", (registration_id,))
    registration = cursor.fetchone()
    if registration is None:
        raise RegistrationNotFound
    schedule = lock_schedule(cursor, registration["schedule_id"])
    if schedule["doctor_id"] != doctor_id:
        raise RegistrationNotFound
    signing_doctor(cursor, doctor_id)
    cursor.execute(
        """
        SELECT status, consult_started_at, confirm_doctor_id
          FROM registrations WHERE id = %s FOR UPDATE
        """,
        (registration_id,),
    )
    state = cursor.fetchone()
    cursor.execute("SELECT * FROM medical_records WHERE registration_id = %s FOR SHARE", (registration_id,))
    return state, cursor.fetchone()


def _ensure_open_for_doctors(state, doctor_id):
    if state["status"] not in ("booked", "checked_in"):
        raise RegistrationClosed
    if state["status"] == "checked_in" and state["consult_started_at"] is None:
        raise ConsultationNotStarted
    if state["confirm_doctor_id"] not in (None, doctor_id):
        raise RegistrationNotFound


def _start_consultation(cursor, registration_id, doctor_id, *, force=False):
    if force:
        cursor.execute(
            """
            UPDATE registrations
               SET consult_started_at = NOW(), confirm_doctor_id = %s,
                   status_changed_at = NOW()
             WHERE id = %s
            """,
            (doctor_id, registration_id),
        )
    else:
        cursor.execute(
            """
            UPDATE registrations
               SET consult_started_at = COALESCE(consult_started_at, NOW()),
                   confirm_doctor_id = COALESCE(confirm_doctor_id, %s),
                   status_changed_at = NOW()
             WHERE id = %s
            """,
            (doctor_id, registration_id),
        )


def start_consultation(registration_id, *, doctor_id, account_id=None):
    with transaction() as cursor:
        state, record = _record_context(cursor, registration_id, doctor_id)
        if state["status"] != "checked_in":
            raise InvalidTransition("NOT_CHECKED_IN", "该挂号尚未签到，不能接诊。")
        if state["consult_started_at"] is not None:
            raise InvalidTransition("ALREADY_IN_CONSULTATION", "该患者已进入接诊，不能重复开始。")
        if state["confirm_doctor_id"] not in (None, doctor_id):
            raise RegistrationNotFound
        cursor.execute(
            """
            UPDATE registrations
               SET consult_started_at = NOW(), confirm_doctor_id = %s,
                   status_changed_at = NOW(), status_changed_by = %s
             WHERE id = %s AND consult_started_at IS NULL
            """,
            (doctor_id, account_id, registration_id),
        )
        if cursor.rowcount != 1:
            raise InvalidTransition("ALREADY_IN_CONSULTATION", "另一位医生已开始接诊。")
        return True


def return_to_queue(registration_id, *, doctor_id, account_id=None):
    """Give up an in-progress consultation before the record is confirmed."""
    with transaction() as cursor:
        state, record = _record_context(cursor, registration_id, doctor_id)
        if state["status"] != "checked_in" or state["consult_started_at"] is None:
            raise InvalidTransition("NOT_IN_CONSULTATION", "该患者不在接诊中，不能退回候诊。")
        if record is not None and record["status"] == "confirmed":
            raise RegistrationClosed
        cursor.execute(
            """
            UPDATE registrations
               SET consult_started_at = NULL, confirm_doctor_id = NULL,
                   status_changed_at = NOW(), status_changed_by = %s
             WHERE id = %s AND confirm_doctor_id = %s AND status = 'checked_in'
            """,
            (account_id, registration_id, doctor_id),
        )
        if cursor.rowcount != 1:
            raise RegistrationNotFound
        return True


def save_medical_record_draft(registration_id, diagnosis, prescription, *, doctor_id, account_id=None):
    with transaction() as cursor:
        state, record = _record_context(cursor, registration_id, doctor_id)
        _ensure_open_for_doctors(state, doctor_id)
        if record is not None and record["status"] == "confirmed":
            raise RegistrationClosed
        _start_consultation(cursor, registration_id, doctor_id, force=state["status"] == "booked")
        if record is None:
            cursor.execute(
                """
                INSERT INTO medical_records
                    (diagnosis, prescription, registration_id, doctor_id, status, version)
                VALUES (%s, %s, %s, %s, 'draft', 1)
                """,
                (diagnosis, prescription, registration_id, doctor_id),
            )
            return cursor.lastrowid
        cursor.execute(
            """
            UPDATE medical_records
               SET diagnosis = %s, prescription = %s, updated_at = NOW()
             WHERE id = %s AND status = 'draft'
            """,
            (diagnosis, prescription, record["id"]),
        )
        return record["id"]


def create_medical_record(registration_id, diagnosis, prescription, *, doctor_id, account_id=None):
    """Legacy one-step entry: insert and confirm in the same transaction.

    Kept for the existing smoke scripts and for a doctor entering a record directly
    from a booked registration. The doctor workbench uses draft + confirm instead.
    """
    with transaction() as cursor:
        state, record = _record_context(cursor, registration_id, doctor_id)
        if record is not None:
            raise DuplicateMedicalRecord
        _ensure_open_for_doctors(state, doctor_id)
        _start_consultation(cursor, registration_id, doctor_id, force=state["status"] == "booked")
        cursor.execute(
            """
            INSERT INTO medical_records
                (diagnosis, prescription, registration_id, doctor_id, status, version,
                 confirmed_at, confirmed_by)
            VALUES (%s, %s, %s, %s, 'confirmed', 1, NOW(), %s)
            """,
            (diagnosis, prescription, registration_id, doctor_id, account_id),
        )
        record_id = cursor.lastrowid
        cursor.execute(
            """
            UPDATE registrations
               SET status = 'completed', status_changed_at = NOW(), status_changed_by = %s
             WHERE id = %s
            """,
            (account_id, registration_id),
        )
        write_audit(cursor, "record.confirm", "medical_record", record_id, details={"registration_id": registration_id})
        return record_id


def confirm_medical_record(registration_id, *, doctor_id, account_id=None):
    """Confirm a draft and close the registration atomically; repeated calls are safe."""
    with transaction() as cursor:
        state, record = _record_context(cursor, registration_id, doctor_id)
        _ensure_open_for_doctors(state, doctor_id)
        if record is None:
            raise ConsultationNotStarted("请先暂存病历草稿，再确认病历。")
        if record["status"] == "confirmed":
            return record["id"]
        cursor.execute(
            """
            UPDATE medical_records
               SET status = 'confirmed', version = 1, confirmed_at = NOW(),
                   confirmed_by = %s, updated_at = NOW()
             WHERE id = %s AND status = 'draft'
            """,
            (account_id, record["id"]),
        )
        if cursor.rowcount != 1:
            raise RegistrationClosed
        cursor.execute(
            """
            UPDATE registrations
               SET status = 'completed', status_changed_at = NOW(), status_changed_by = %s
             WHERE id = %s
            """,
            (account_id, registration_id),
        )
        return record["id"]


def revise_medical_record(record_id, diagnosis, prescription, reason, *,
                          doctor_id=None, account_id=None, is_admin=False):
    """Keep the old confirmed text as an immutable snapshot and bump the version."""
    reason = (reason or "").strip()
    if not reason:
        raise RevisionReasonRequired
    reason = reason[:200]
    with transaction() as cursor:
        cursor.execute("SELECT * FROM medical_records WHERE id = %s FOR UPDATE", (record_id,))
        record = cursor.fetchone()
        if record is None:
            raise RegistrationNotFound
        if record["status"] != "confirmed":
            raise RecordNotConfirmed
        if is_admin:
            if doctor_id is not None:
                signing_doctor(cursor, doctor_id)
        else:
            if doctor_id is None or record["doctor_id"] != doctor_id:
                raise RegistrationNotFound
            signing_doctor(cursor, doctor_id)
        cursor.execute(
            """
            INSERT INTO medical_record_revisions
                (record_id, version, diagnosis, prescription, revised_by, reason)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (record_id, record["version"], record["diagnosis"], record["prescription"], account_id, reason),
        )
        cursor.execute(
            """
            UPDATE medical_records
               SET diagnosis = %s, prescription = %s, version = version + 1,
                   revision_reason = %s, updated_at = NOW()
             WHERE id = %s
            """,
            (diagnosis, prescription, reason, record_id),
        )
        return record["version"] + 1


def list_record_revisions(record_id):
    return fetch_all(
        """
        SELECT id, record_id, version, diagnosis, prescription, revised_by, revised_at, reason
          FROM medical_record_revisions
         WHERE record_id = %s
         ORDER BY version DESC
        """,
        (record_id,),
    )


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

@click.command("settle-no-show")
@click.option("--dry-run", is_flag=True, help="只统计不落库。")
@with_appcontext
def settle_no_show_command(dry_run):
    """把已结束排班里未签到/过号未复签的挂号结算为 no_show。"""
    if dry_run:
        row = fetch_one(
            """
            SELECT COUNT(*) AS pending FROM registrations AS r
            JOIN schedules AS s ON s.id = r.schedule_id
            WHERE r.status IN ('booked', 'missed')
              AND TIMESTAMP(s.visit_date,
                    CASE s.time_slot WHEN 'AM' THEN '12:00:00'
                                     WHEN 'PM' THEN '17:00:00' ELSE '17:00:00' END) < NOW()
            """
        )
        click.echo(f'待结算 {row["pending"]} 条。')
        return
    settled = settle_no_show()
    click.echo(f'已结算 {settled} 条未到诊记录。')
