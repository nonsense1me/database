import secrets
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from uuid import uuid4

import click
import mysql.connector
from flask import current_app, g
from flask.cli import with_appcontext

from .migration import prepare_database


MAX_REMAINING_SLOTS = 2_147_483_647

# —— 放号与限号参数（对应 docs/booking-state-contract.md §8，答辩演示值）——
BOOK_AHEAD_DAYS = 14                 # 只开放未来 14 天内的排班
BOOK_CLOSE_MINUTES_BEFORE_START = 120  # 开诊前 120 分钟停挂
REFUND_COOLDOWN_DAYS = 7             # 退号冷却统计窗口
REFUND_LIMIT_IN_COOLDOWN = 3         # 窗口内主动退号达到 3 次，暂停线上预约
REFUND_DEADLINE_HOURS = 2            # 线上退号截止：开诊前 2 小时
TIME_SLOT_START = {"AM": time(8, 0), "PM": time(13, 0), "FULL": time(8, 0)}
TIME_SLOT_END = {"AM": time(12, 0), "PM": time(17, 0), "FULL": time(17, 0)}
CHECKIN_OPEN_MINUTES = 120        # 开诊前 120 分钟开始签到
NO_SHOW_WINDOW_DAYS = 90          # 爽约统计窗口
NO_SHOW_LIMIT = 2                 # 窗口内爽约达到 2 次即冻结
FREEZE_DAYS = 7                   # 冻结时长
CHECKIN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def masked_identity(column):
    return f"""CASE WHEN CHAR_LENGTH({column}) = 18
        THEN CONCAT('**************', RIGHT({column}, 4))
        ELSE '******************' END AS masked_identity_number"""


MASKED_PATIENT_IDENTITY = masked_identity("p.identity_number")


class ScheduleLocked(Exception):
    """A registration protects the identity of the schedule."""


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


class BookingWindowClosed(Exception):
    """The schedule is outside the open-booking or before the cut-off time."""


class CheckinWindowClosed(Exception):
    """The registration is outside the check-in window."""


class InvalidTransition(Exception):
    """The registration is not in a state that allows this operation."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class ScheduleHasConsultation(Exception):
    """The schedule still has a patient in consultation, so it cannot be suspended."""


class BookingLimitExceeded(Exception):
    """A patient-level booking limit blocks this registration."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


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
        SELECT p.id, p.name, p.verification_status, {MASKED_PATIENT_IDENTITY},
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
        SELECT p.id, p.name, p.verification_status, {MASKED_PATIENT_IDENTITY},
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
    with get_db().cursor() as cursor:
        cursor.execute(
            """
            UPDATE patients SET verification_status = 'verified'
            WHERE id = %s AND verification_status = 'online_unverified'
              AND identity_number = %s AND phone_number = %s
            """,
            (patient_id, identity_number, phone_number),
        )
        return cursor.rowcount == 1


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


def list_schedules(department_id, doctor_id, *, visit_date=None, include_past=False):
    return fetch_all(
        f"""
        SELECT s.id, s.id AS schedule_id, s.visit_date, s.time_slot, s.remaining_slots,
               s.doctor_id, st.name AS doctor_name, st.title, d.registration_fee,
               dept.id AS department_id, dept.name AS department_name
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = s.department_id
        WHERE (%s OR (s.visit_date >= CURRENT_DATE AND s.status = 'open' AND {ACTIVE_DOCTOR} AND dept.status = 'active' AND dept.id = st.department_id))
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
        """
        SELECT s.id, s.doctor_id, s.visit_date, s.time_slot, s.remaining_slots,
               st.name AS doctor_name,
               EXISTS (SELECT 1 FROM registrations AS r
                       WHERE r.schedule_id = s.id AND r.status <> 'cancelled') AS has_registrations
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN staff AS st ON st.id = d.staff_id
        WHERE s.id = %s
        """,
        (schedule_id,),
    )


def lock_schedule(cursor, schedule_id):
    cursor.execute("SELECT * FROM schedules WHERE id = %s FOR UPDATE", (schedule_id,))
    return cursor.fetchone()


def eligible_doctor(cursor, doctor_id, department_id=None, *, check_department=True):
    cursor.execute(
        f"""
        SELECT st.department_id, d.registration_fee FROM doctors AS d
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = st.department_id
        WHERE d.id = %s AND {ACTIVE_DOCTOR}
          AND (NOT %s OR (dept.status = 'active' AND (%s IS NULL OR dept.id = %s)))
        FOR SHARE
        """,
        (doctor_id, check_department, department_id, department_id),
    )
    doctor = cursor.fetchone()
    if doctor is None:
        raise ScheduleUnavailable
    return doctor


def create_schedule(doctor_id, visit_date, remaining_slots, time_slot="FULL"):
    with transaction() as cursor:
        doctor = eligible_doctor(cursor, doctor_id)
        cursor.execute(
            """
            INSERT INTO schedules (doctor_id, visit_date, time_slot, remaining_slots, department_id)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (doctor_id, visit_date, time_slot, remaining_slots, doctor["department_id"]),
        )
        return cursor.lastrowid


def update_schedule(schedule_id, doctor_id, visit_date, time_slot="FULL"):
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            return False
        if (doctor_id, visit_date, time_slot) == (schedule["doctor_id"], schedule["visit_date"], schedule["time_slot"]):
            return True
        # Booking and cancellation lock the same schedule first. The locking
        # read sees any registration committed while this request was waiting.
        cursor.execute(
            "SELECT id FROM registrations WHERE schedule_id = %s AND status <> 'cancelled' LIMIT 1 FOR SHARE",
            (schedule_id,),
        )
        if cursor.fetchone():
            raise ScheduleLocked
        doctor = eligible_doctor(cursor, doctor_id)
        cursor.execute(
            """
            UPDATE schedules SET doctor_id = %s, visit_date = %s, time_slot = %s, department_id = %s
            WHERE id = %s
            """,
            (doctor_id, visit_date, time_slot, doctor["department_id"], schedule_id),
        )
        return True


def adjust_schedule_slots(schedule_id, delta):
    with transaction() as cursor:
        if lock_schedule(cursor, schedule_id) is None:
            return False
        max_slots = MAX_REMAINING_SLOTS
        if delta > 0:
            cursor.execute(
                "SELECT COUNT(*) AS booked FROM registrations WHERE schedule_id = %s AND status = 'booked'",
                (schedule_id,),
            )
            max_slots -= cursor.fetchone()["booked"]
        cursor.execute(
            """
            UPDATE schedules SET remaining_slots = remaining_slots + %s
            WHERE id = %s AND remaining_slots + %s BETWEEN 0 AND %s
            """,
            (delta, schedule_id, delta, max_slots),
        )
        return cursor.rowcount == 1


def schedule_start(schedule):
    """排班开诊时刻：由 visit_date 与 time_slot 推导（时段定义见契约文档 §2.2）。"""
    start = TIME_SLOT_START.get(schedule["time_slot"], time(8, 0))
    return datetime.combine(schedule["visit_date"], start)


def schedule_end(schedule):
    """排班结束时刻，用于签到窗口与未到诊结算。"""
    end = TIME_SLOT_END.get(schedule["time_slot"], time(17, 0))
    return datetime.combine(schedule["visit_date"], end)


def new_checkin_code(cursor):
    """生成全库唯一的 12 位核销码，唯一索引兜底。"""
    for _ in range(5):
        code = "".join(secrets.choice(CHECKIN_CODE_ALPHABET) for _ in range(12))
        cursor.execute("SELECT 1 FROM registrations WHERE checkin_code = %s", (code,))
        if cursor.fetchone() is None:
            return code
    raise RuntimeError("核销码生成失败，请重试。")


def booking_window_error(now, schedule):
    """放号/停挂校验。返回错误文案，None 表示可以预约。"""
    start = schedule_start(schedule)
    if schedule["visit_date"] < now.date():
        return "该排班已过期，请选择今天或之后的排班。"
    if schedule["visit_date"] > (now + timedelta(days=BOOK_AHEAD_DAYS)).date():
        return f"排班只开放未来 {BOOK_AHEAD_DAYS} 天内的预约。"
    if now >= start - timedelta(minutes=BOOK_CLOSE_MINUTES_BEFORE_START):
        return (
            f"开诊前 {BOOK_CLOSE_MINUTES_BEFORE_START // 60} 小时停止挂号，"
            "请选择更晚的排班，或到医院窗口办理。"
        )
    return None


def enforce_booking_limits(cursor, patient_id, schedule, now):
    """患者维度的限号规则（契约文档 §4.2）。命中时抛出 BookingLimitExceeded。"""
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
        (
            schedule["visit_date"], schedule["department_id"],
            schedule["visit_date"], schedule["time_slot"],
            patient_id, schedule["id"],
        ),
    )
    counts = cursor.fetchone() or {}
    if counts.get("same_day_dept"):
        raise BookingLimitExceeded(
            "LIMIT_DAY_DEPT", "同一患者同一天在同一科室只能预约 1 个号。"
        )
    if (counts.get("same_day_slot") or 0) >= 2:
        raise BookingLimitExceeded(
            "LIMIT_SLOT", "同一患者同一就诊日的同一时段最多预约 2 个号。"
        )

    cursor.execute(
        """
        SELECT COUNT(*) AS no_shows
        FROM registrations AS r
        JOIN patients AS p ON p.id = r.patient_id
        WHERE r.patient_id = %s AND r.status = 'no_show'
          AND COALESCE(r.no_show_at, r.registered_at) >= %s
          AND COALESCE(r.no_show_at, r.registered_at) > COALESCE(p.unfrozen_at, '1970-01-01')
        """,
        (patient_id, now - timedelta(days=NO_SHOW_WINDOW_DAYS)),
    )
    no_shows = (cursor.fetchone() or {}).get("no_shows") or 0
    if no_shows >= NO_SHOW_LIMIT:
        raise BookingLimitExceeded(
            "FROZEN_NO_SHOW",
            f"{NO_SHOW_WINDOW_DAYS} 天内爽约 {no_shows} 次，线上预约已冻结，请到医院窗口办理。",
        )

    cursor.execute(
        """
        SELECT COUNT(*) AS refunds
        FROM registrations
        WHERE patient_id = %s AND status = 'cancelled'
          AND COALESCE(cancelled_by_reason, 'user') <> 'suspended'
          AND registered_at >= %s
        """,
        (patient_id, now - timedelta(days=REFUND_COOLDOWN_DAYS)),
    )
    refunds = (cursor.fetchone() or {}).get("refunds") or 0
    if refunds >= REFUND_LIMIT_IN_COOLDOWN:
        raise BookingLimitExceeded(
            "LIMIT_REFUND_COOLDOWN",
            f"{REFUND_COOLDOWN_DAYS} 天内已退号 {refunds} 次，请到医院窗口办理。",
        )


def create_registration(patient_id, schedule_id):
    now = datetime.now()
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            raise ScheduleUnavailable
        if schedule.get("status", "open") != "open":
            raise InvalidTransition("SCHEDULE_SUSPENDED", "该排班已停诊，请选择其他排班。")
        window_error = booking_window_error(now, schedule)
        if window_error:
            raise BookingWindowClosed(window_error)
        enforce_booking_limits(cursor, patient_id, schedule, now)
        doctor = eligible_doctor(cursor, schedule["doctor_id"], schedule["department_id"])
        # Different schedules do not share a row lock. This patient lock serializes
        # the verification check and limit across any schedules they try to book.
        cursor.execute("SELECT verification_status FROM patients WHERE id = %s FOR UPDATE", (patient_id,))
        patient = cursor.fetchone()
        if patient and patient["verification_status"] == "online_unverified":
            cursor.execute(
                "SELECT id FROM registrations WHERE patient_id = %s AND status = 'booked' LIMIT 1 FOR SHARE",
                (patient_id,),
            )
            if cursor.fetchone():
                raise UnverifiedPatientLimit
        cursor.execute(
            """
            UPDATE schedules SET remaining_slots = remaining_slots - 1
            WHERE id = %s AND remaining_slots > 0 AND visit_date >= CURRENT_DATE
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
            (patient_id, schedule_id, doctor["registration_fee"], checkin_code),
        )
        return cursor.lastrowid


# ---------------------------------------------------------------- Z3：停诊

def suspend_schedule(schedule_id, actor_id=None, reason="停诊"):
    """停诊：同事务改排班状态并取消未接诊的挂号；按契约不返号。"""
    with transaction() as cursor:
        schedule = lock_schedule(cursor, schedule_id)
        if schedule is None:
            raise ScheduleUnavailable
        cursor.execute(
            "SELECT 1 FROM registrations WHERE schedule_id = %s AND status = 'checked_in' LIMIT 1",
            (schedule_id,),
        )
        if cursor.fetchone() is not None:
            raise ScheduleHasConsultation
        cursor.execute(
            "UPDATE schedules SET status = 'suspended', suspend_reason = %s WHERE id = %s",
            (reason, schedule_id),
        )
        cursor.execute(
            """
            UPDATE registrations AS r
            SET r.status = 'cancelled', r.cancelled_by_reason = 'suspended',
                r.cancel_reason = %s,
                r.status_changed_at = NOW(), r.status_changed_by = %s,
                r.cancelled_doctor_id = %s, r.cancelled_department_id = %s,
                r.cancelled_visit_date = %s, r.cancelled_time_slot = %s
            WHERE r.schedule_id = %s AND r.status = 'booked'
            """,
            (reason[:200], actor_id, schedule["doctor_id"], schedule["department_id"],
             schedule["visit_date"], schedule["time_slot"], schedule_id),
        )
        return cursor.rowcount


# ---------------------------------------------------------------- Z4：签到与候诊

def _load_registration_for_update(cursor, registration_id):
    cursor.execute(
        """
        SELECT r.id, r.patient_id, r.schedule_id, r.status, r.queue_no, r.checkin_code
        FROM registrations AS r WHERE r.id = %s FOR UPDATE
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
    """签到并领取候诊序号。重复签到返回原序号，不重复发号。"""
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute(
            "SELECT schedule_id FROM registrations WHERE id = %s", (registration_id,)
        )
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

        start = schedule_start(schedule)
        end = schedule_end(schedule)
        if now < start - timedelta(minutes=CHECKIN_OPEN_MINUTES):
            raise CheckinWindowClosed("未到签到时间：开诊前 120 分钟才可签到。")
        if now > end:
            raise CheckinWindowClosed("签到时间已过，请到医院窗口处理。")

        cursor.execute(
            "SELECT verification_status FROM patients WHERE id = %s",
            (registration["patient_id"],),
        )
        verification = (cursor.fetchone() or {}).get("verification_status")
        if verification != "verified":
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
    """叫号未到：checked_in -> missed，保留复签资格，不返号。"""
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
            SET status = 'missed', missed_at = %s, status_changed_at = %s, status_changed_by = %s
            WHERE id = %s AND status = 'checked_in'
            """,
            (now, now, actor_id, registration_id),
        )
        if cursor.rowcount != 1:
            raise InvalidTransition("NOT_CHECKED_IN", "只有已签到的挂号可以标记过号。")
        return {"status": "missed"}


def recheck(registration_id, actor_id=None, *, doctor_id=None, now=None):
    """过号复签：missed -> checked_in，领取新的队尾号。"""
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


# ---------------------------------------------------------------- Z5：未到诊结算

def settle_no_show(now=None):
    """把已经结束的排班中未签到/过号未复签的挂号结算为 no_show。幂等。"""
    now = now or datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            UPDATE registrations AS r
            JOIN schedules AS s ON s.id = r.schedule_id
            SET r.status = 'no_show', r.no_show_at = %s, r.status_changed_at = %s
            WHERE r.status IN ('booked', 'missed')
              AND TIMESTAMP(s.visit_date,
                    CASE s.time_slot WHEN 'AM' THEN '12:00:00'
                                     WHEN 'PM' THEN '17:00:00' ELSE '17:00:00' END) < %s
            """,
            (now, now, now),
        )
        return cursor.rowcount


def unfreeze_patient(patient_id, actor_id=None, reason=None):
    """管理员解封：记录解封时间与原因，之后只统计解封后新增的爽约。"""
    reason = (reason or "").strip()
    if not reason:
        raise InvalidTransition("REASON_REQUIRED", "解封必须填写原因。")
    now = datetime.now()
    with transaction() as cursor:
        cursor.execute(
            """
            UPDATE patients
            SET unfrozen_at = %s, unfrozen_by = %s, unfreeze_reason = %s
            WHERE id = %s
            """,
            (now, actor_id, reason[:200], patient_id),
        )
        if cursor.rowcount != 1:
            raise RegistrationNotFound
    return {"patient_id": patient_id, "unfrozen_at": now.isoformat(sep=" ", timespec="seconds")}


def freeze_status(patient_id, now=None):
    """返回患者是否被爽约冻结及剩余天数。"""
    now = now or datetime.now()
    row = fetch_one(
        """
        SELECT COUNT(*) AS no_shows, MAX(COALESCE(r.no_show_at, r.registered_at)) AS latest,
               p.unfrozen_at
        FROM registrations AS r
        JOIN patients AS p ON p.id = r.patient_id
        WHERE r.patient_id = %s AND r.status = 'no_show'
          AND COALESCE(r.no_show_at, r.registered_at) >= %s
          AND COALESCE(r.no_show_at, r.registered_at) > COALESCE(p.unfrozen_at, '1970-01-01')
        GROUP BY p.unfrozen_at
        """,
        (patient_id, now - timedelta(days=NO_SHOW_WINDOW_DAYS)),
    )
    count = (row or {}).get("no_shows") or 0
    if count < NO_SHOW_LIMIT:
        return {"frozen": False, "no_shows": count, "frozen_until": None,
                "unfrozen_at": (row or {}).get("unfrozen_at")}
    until = (row["latest"] or now) + timedelta(days=FREEZE_DAYS)
    return {"frozen": now < until, "no_shows": count, "frozen_until": until if now < until else None}


def cancel_registration(registration_id, actor_id=None, reason=None, *,
                        channel="counter", patient_id=None, now=None):
    """退号。

    channel="counter"：窗口代退，必须填写原因，可退当日号；
    channel="online"：患者自助退号，只允许开诊前 2 小时之前、且非当日号。
    """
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
        else:
            reason = "user"
            deadline = schedule_start(schedule) - timedelta(hours=REFUND_DEADLINE_HOURS)
            if now >= deadline:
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
            UPDATE registrations AS r SET r.status = 'cancelled',
                r.cancelled_by_reason = %s, r.cancel_reason = %s,
                r.status_changed_at = NOW(), r.status_changed_by = %s,
                r.cancelled_doctor_id = %s, r.cancelled_department_id = %s,
                r.cancelled_visit_date = %s, r.cancelled_time_slot = %s
            WHERE r.id = %s AND r.status = 'booked'
              AND NOT EXISTS (SELECT 1 FROM medical_records AS m WHERE m.registration_id = r.id)
            """,
            (channel, reason, actor_id, schedule["doctor_id"], schedule["department_id"],
             schedule["visit_date"], schedule["time_slot"], registration_id),
        )
        if cursor.rowcount != 1:
            raise RegistrationClosed
        if schedule["remaining_slots"] >= MAX_REMAINING_SLOTS:
            raise SlotLimitExceeded
        cursor.execute("UPDATE schedules SET remaining_slots = remaining_slots + 1 WHERE id = %s", (schedule_id,))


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
    SELECT d.id, d.staff_id, st.name, st.title, st.department_id, st.status,
           d.registration_fee, d.license_no, d.can_schedule, dept.name AS department_name,
           (SELECT COUNT(*) FROM schedules AS s WHERE s.doctor_id = d.id) AS schedule_count
    FROM doctors AS d
    JOIN staff AS st ON st.id = d.staff_id
    JOIN departments AS dept ON dept.id = st.department_id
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


def create_doctor(name, title, department_id, *, fee=0, license_no=None):
    with transaction() as cursor:
        cursor.execute(
            """
            INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type)
            VALUES (%s, %s, %s, %s, 'doctor', 'contract')
            """,
            (uuid4().hex, name, title, department_id),
        )
        cursor.execute(
            "INSERT INTO doctors (staff_id, registration_fee, license_no) VALUES (%s, %s, %s)",
            (cursor.lastrowid, fee, license_no),
        )
        return cursor.lastrowid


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

@click.command('settle-no-show')
@click.option('--dry-run', is_flag=True, help='只统计不落库。')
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
        click.echo(f'待结算 {row[pending]} 条。')
        return
    settled = settle_no_show()
    click.echo(f'已结算 {settled} 条未到诊记录。')
