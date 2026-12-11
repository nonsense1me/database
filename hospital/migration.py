"""Upgrade existing project databases in place during administrator setup."""

from pathlib import Path

SQL_DIRECTORY = Path(__file__).resolve().parent.parent / "sql"


def run_sql(cursor, name, parameters=()):
    cursor.execute((SQL_DIRECTORY / name).read_text(encoding="utf-8"), parameters)
    while cursor.nextset():
        pass


def prepare_database(connection, *, seed=False):
    # Serialize setup commands. MySQL DDL commits implicitly, so each migration
    # step has a column marker and can be resumed after an interrupted setup.
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(CONCAT('hospital-schema:', DATABASE()), 10)")
        if cursor.fetchone()[0] != 1:
            raise RuntimeError("数据库初始化正在运行，请稍后重试。")
        try:
            run_sql(cursor, "schema.sql")
            upgrade_schema(cursor)
            upgrade_workflow_schema(cursor)
            if seed:
                run_sql(cursor, "seed.sql")
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor.execute("SELECT RELEASE_LOCK(CONCAT('hospital-schema:', DATABASE()))")
            cursor.fetchone()


def upgrade_schema(cursor):
    cursor.execute("""
        SELECT TABLE_NAME, COLUMN_NAME
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    """)
    columns = set(cursor.fetchall())
    if ("departments", "dept_category") not in columns:
        cursor.execute("""
            ALTER TABLE departments
                ADD dept_category ENUM('clinical', 'nursing', 'pharmacy', 'technical', 'administration', 'support')
                    NOT NULL DEFAULT 'clinical',
                ADD status ENUM('active', 'inactive') NOT NULL DEFAULT 'active'
        """)
    if ("doctors", "name") in columns:
        cursor.execute("""
            INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type)
            SELECT CONCAT('LEGACY-', id), name, title, department_id, 'doctor', 'contract'
            FROM doctors
            ON DUPLICATE KEY UPDATE id = staff.id
        """)
        if ("doctors", "staff_id") not in columns:
            cursor.execute("ALTER TABLE doctors ADD staff_id INT UNSIGNED")
        cursor.execute("""
            UPDATE doctors AS d JOIN staff AS s ON s.staff_no = CONCAT('LEGACY-', d.id)
            SET d.staff_id = s.id
        """)
        cursor.execute("""
            ALTER TABLE doctors
                MODIFY staff_id INT UNSIGNED NOT NULL,
                ADD UNIQUE (staff_id),
                ADD license_no VARCHAR(40) UNIQUE,
                ADD registration_fee DECIMAL(8,2) NOT NULL DEFAULT 0,
                ADD can_schedule BOOLEAN NOT NULL DEFAULT TRUE,
                ADD CONSTRAINT ck_doctors_fee CHECK (registration_fee >= 0),
                ADD CONSTRAINT fk_doctors_staff FOREIGN KEY (staff_id) REFERENCES staff (id),
                DROP FOREIGN KEY fk_doctors_department,
                DROP COLUMN name, DROP COLUMN title, DROP COLUMN department_id
        """)
    if ("schedules", "time_slot") not in columns:
        if ("schedules", "department_id") not in columns:
            cursor.execute("ALTER TABLE schedules ADD department_id INT UNSIGNED")
        cursor.execute("""
            UPDATE schedules AS q JOIN doctors AS d ON d.id = q.doctor_id
            JOIN staff AS s ON s.id = d.staff_id
            SET q.department_id = s.department_id WHERE q.department_id IS NULL
        """)
        cursor.execute("""
            ALTER TABLE schedules
                MODIFY department_id INT UNSIGNED NOT NULL,
                ADD CONSTRAINT fk_schedules_department FOREIGN KEY (department_id) REFERENCES departments (id),
                ADD time_slot ENUM('AM', 'PM', 'FULL') NOT NULL DEFAULT 'FULL',
                ADD CONSTRAINT uq_schedules_doctor_date_slot UNIQUE (doctor_id, visit_date, time_slot)
        """)
    cursor.execute("SHOW INDEX FROM schedules WHERE Key_name = 'uq_schedules_doctor_date'")
    if cursor.fetchall():
        cursor.execute("ALTER TABLE schedules DROP INDEX uq_schedules_doctor_date")
    if ("registrations", "actual_fee") not in columns:
        cursor.execute("""
            ALTER TABLE registrations
                MODIFY status ENUM('booked', 'completed', 'cancelled') NOT NULL DEFAULT 'booked',
                ADD actual_fee DECIMAL(8,2),
                ADD CONSTRAINT ck_registrations_fee CHECK (actual_fee >= 0),
                ADD effective_patient_id INT UNSIGNED GENERATED ALWAYS AS (
                    CASE WHEN status <> 'cancelled' THEN patient_id END
                ) VIRTUAL,
                ADD CONSTRAINT uq_registrations_effective UNIQUE (schedule_id, effective_patient_id),
                ADD INDEX ix_registrations_patient (patient_id)
        """)
    if ("registrations", "cancelled_doctor_id") not in columns:
        cursor.execute("""
            ALTER TABLE registrations
                ADD cancelled_doctor_id INT UNSIGNED,
                ADD cancelled_department_id INT UNSIGNED,
                ADD cancelled_visit_date DATE,
                ADD cancelled_time_slot ENUM('AM', 'PM', 'FULL'),
                ADD CONSTRAINT fk_cancelled_doctor FOREIGN KEY (cancelled_doctor_id) REFERENCES doctors (id),
                ADD CONSTRAINT fk_cancelled_department FOREIGN KEY (cancelled_department_id) REFERENCES departments (id)
        """)
    cursor.execute("SHOW INDEX FROM registrations WHERE Key_name = 'uq_registrations_patient_schedule'")
    if cursor.fetchall():
        cursor.execute("ALTER TABLE registrations DROP INDEX uq_registrations_patient_schedule")
    if ("sys_accounts", "patient_id") not in columns:
        cursor.execute("""
            ALTER TABLE sys_accounts
                MODIFY staff_id INT UNSIGNED,
                ADD patient_id INT UNSIGNED UNIQUE,
                MODIFY role ENUM('admin', 'registrar', 'doctor', 'patient') NOT NULL,
                ADD CONSTRAINT fk_accounts_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
                ADD CONSTRAINT ck_accounts_owner CHECK (
                    (role = 'patient' AND patient_id IS NOT NULL AND staff_id IS NULL)
                    OR (role <> 'patient' AND staff_id IS NOT NULL AND patient_id IS NULL)
                )
        """)
    if ("medical_records", "doctor_id") not in columns:
        cursor.execute("""
            ALTER TABLE medical_records
                ADD doctor_id INT UNSIGNED,
                ADD CONSTRAINT fk_medical_records_doctor FOREIGN KEY (doctor_id) REFERENCES doctors (id)
        """)


WORKFLOW_COLUMNS = {
    "sys_accounts": {
        "account_status": "ENUM('pending_activation','active','disabled') NOT NULL DEFAULT 'active'",
        "session_version": "INT UNSIGNED NOT NULL DEFAULT 1",
    },
    "patients": {
        "phone_number": "VARCHAR(16) CHARACTER SET ascii",
        "verification_status": "ENUM('verified','online_unverified') NOT NULL DEFAULT 'verified'",
        "no_show_count": "INT UNSIGNED NOT NULL DEFAULT 0",
        "booking_banned_until": "DATETIME",
        "unfrozen_at": "DATETIME",
        "unfrozen_by": "INT UNSIGNED",
        "unfreeze_reason": "VARCHAR(200)",
    },
    "doctors": {"can_sign_record": "BOOLEAN NOT NULL DEFAULT TRUE"},
    "schedules": {
        "total_slots": "BIGINT UNSIGNED",
        "room": "VARCHAR(80)",
        "start_time": "TIME",
        "end_time": "TIME",
        "registration_fee": "DECIMAL(8,2)",
        "release_time": "DATETIME",
        "booking_deadline": "DATETIME",
        "status": "ENUM('open','closed','suspended') NOT NULL DEFAULT 'open'",
        "suspend_reason": "VARCHAR(255)",
        "next_queue_no": "INT UNSIGNED NOT NULL DEFAULT 0",
    },
    "registrations": {
        "booking_no": "VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin",
        "checkin_code": "CHAR(12) CHARACTER SET ascii COLLATE ascii_bin",
        "booking_type": "ENUM('advance','same_day')",
        "queue_no": "INT UNSIGNED",
        "is_missed_call": "BOOLEAN NOT NULL DEFAULT FALSE",
        "missed_call_count": "INT UNSIGNED NOT NULL DEFAULT 0",
        "checked_in_at": "DATETIME",
        "consult_started_at": "DATETIME",
        "completed_at": "DATETIME",
        "cancel_reason": "VARCHAR(255)",
        "cancelled_by_reason": "ENUM('user','counter','suspended','no_show')",
        "cancelled_at": "DATETIME",
        "cancelled_by": "INT UNSIGNED",
        "slot_released": "BOOLEAN",
        "no_show_at": "DATETIME",
    },
    "medical_records": {
        "chief_complaint": "TEXT",
        "status": "ENUM('draft','confirmed') NOT NULL DEFAULT 'confirmed'",
        "confirmed_by": "INT UNSIGNED",
        "confirmed_at": "DATETIME",
        "version": "INT UNSIGNED NOT NULL DEFAULT 1",
        "revision_reason": "VARCHAR(200)",
        "created_at": "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP",
        "updated_at": "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP",
    },
    "medical_record_revisions": {
        "chief_complaint": "TEXT",
    },
}


WORKFLOW_COLUMN_RENAMES = (
    ("patients", "phone", "phone_number"),
    ("patients", "verify_status", "verification_status"),
    ("registrations", "consult_start_at", "consult_started_at"),
    ("registrations", "checkin_time", "checked_in_at"),
    ("medical_records", "record_status", "status"),
    ("medical_records", "version_no", "version"),
    ("medical_record_revisions", "medical_record_id", "record_id"),
    ("medical_record_revisions", "version_no", "version"),
)
REGISTRATION_STATUS_COLUMN = "enum('booked','completed','cancelled','checked_in','in_consultation','no_show','pending_pay','missed')"


def upgrade_workflow_schema(cursor):
    cursor.execute("""
        SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, GENERATION_EXPRESSION
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    """)
    existing = {
        (table, name): (column_type, nullable == "YES", generation_expression)
        for table, name, column_type, nullable, generation_expression in cursor.fetchall()
    }
    for table, previous, canonical in WORKFLOW_COLUMN_RENAMES:
        old_key, new_key = (table, previous), (table, canonical)
        if old_key in existing and new_key not in existing:
            cursor.execute(f"ALTER TABLE {table} RENAME COLUMN {previous} TO {canonical}")
            existing[new_key] = existing.pop(old_key)
    for table, columns in WORKFLOW_COLUMNS.items():
        additions = [
            f"ADD COLUMN {name} {definition}"
            for name, definition in columns.items()
            if (table, name) not in existing
        ]
        if additions:
            cursor.execute(f"ALTER TABLE {table} " + ", ".join(additions))

    if not existing["sys_accounts", "password_hash"][1]:
        cursor.execute("ALTER TABLE sys_accounts MODIFY password_hash VARCHAR(255)")
    if not existing["medical_record_revisions", "revised_by"][1]:
        cursor.execute("ALTER TABLE medical_record_revisions MODIFY revised_by INT UNSIGNED")
    if existing.get(("registrations", "checkin_code"), ("char(12)", True))[0] == "char(6)":
        cursor.execute("ALTER TABLE registrations MODIFY checkin_code CHAR(12) CHARACTER SET ascii COLLATE ascii_bin")

    if existing["registrations", "status"][0] != REGISTRATION_STATUS_COLUMN:
        cursor.execute(f"""
            ALTER TABLE registrations MODIFY status
                {REGISTRATION_STATUS_COLUMN} NOT NULL DEFAULT 'booked'
        """)
    active_flag = existing.get(("registrations", "active_booking_flag"))
    if active_flag is None or "'missed'" not in active_flag[2]:
        old_column = "active_booking_flag" if active_flag else "effective_patient_id"
        cursor.execute(f"""
            ALTER TABLE registrations
                DROP INDEX uq_registrations_effective, DROP COLUMN {old_column},
                ADD COLUMN active_booking_flag TINYINT GENERATED ALWAYS AS (
                    CASE WHEN status IN ('booked','checked_in','in_consultation','completed','pending_pay','missed') THEN 1 END
                ) VIRTUAL,
                ADD UNIQUE KEY uq_registrations_effective (schedule_id, patient_id, active_booking_flag)
        """)

    # Legacy cancellations always returned their slot. No-show and newer
    # cancellations retain a slot unless their actual transaction released it.
    if existing.get(("registrations", "slot_released"), ("", True))[1]:
        released = "status = 'cancelled'"
        if ("registrations", "cancelled_by_reason") in existing:
            released += " AND COALESCE(cancelled_by_reason, 'user') NOT IN ('suspended', 'no_show')"
        cursor.execute(f"UPDATE registrations SET slot_released = ({released}) WHERE slot_released IS NULL")
        cursor.execute("ALTER TABLE registrations MODIFY slot_released BOOLEAN NOT NULL DEFAULT FALSE")
    if existing.get(("schedules", "total_slots"), ("", True))[1]:
        cursor.execute("""
            UPDATE schedules AS s
            LEFT JOIN (
                SELECT schedule_id, COUNT(*) AS occupied FROM registrations
                WHERE slot_released = FALSE GROUP BY schedule_id
            ) AS slots ON slots.schedule_id = s.id
            SET s.total_slots = s.remaining_slots + COALESCE(slots.occupied, 0)
            WHERE s.total_slots IS NULL
        """)
        cursor.execute("ALTER TABLE schedules MODIFY total_slots BIGINT NOT NULL DEFAULT (remaining_slots)")
    cursor.execute("""
        SELECT TABLE_NAME, CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('sys_accounts', 'registrations', 'schedules')
    """)
    constraints = set(cursor.fetchall())
    if ("registrations", "uq_registrations_booking_no") not in constraints:
        cursor.execute("""
            UPDATE registrations AS r JOIN schedules AS s ON s.id = r.schedule_id
            SET r.booking_no = CONCAT('LEGACY-', r.id),
                r.booking_type = IF(DATE(r.registered_at) = COALESCE(r.cancelled_visit_date, s.visit_date), 'same_day', 'advance')
            WHERE r.booking_no IS NULL
        """)
    if ("sys_accounts", "ck_active_account_password") not in constraints:
        cursor.execute("""
            ALTER TABLE sys_accounts ADD CONSTRAINT ck_active_account_password
            CHECK (account_status <> 'active' OR password_hash IS NOT NULL)
        """)
    if ("schedules", "ck_schedules_capacity") not in constraints:
        cursor.execute("ALTER TABLE schedules ADD CONSTRAINT ck_schedules_capacity CHECK (total_slots >= 0)")
    new_keys = {
        "uq_registrations_booking_no": "booking_no",
        "uq_schedule_checkin_code": "schedule_id, checkin_code",
        "uq_schedule_queue_no": "schedule_id, queue_no",
    }
    additions = [
        f"ADD UNIQUE KEY {name} ({columns})"
        for name, columns in new_keys.items()
        if ("registrations", name) not in constraints
    ]
    if additions:
        cursor.execute("ALTER TABLE registrations " + ", ".join(additions))

    # —— 何欣忆 Q1–Q5：医生工作台、草稿/确认与修订留痕 ——
    # Each column is checked individually because newer schemas already ship
    # some of them; adding them twice would fail with "Duplicate column name".
    if ("doctors", "can_sign_record") not in existing:
        cursor.execute("ALTER TABLE doctors ADD can_sign_record BOOLEAN NOT NULL DEFAULT TRUE")
        existing["doctors", "can_sign_record"] = ("tinyint(1)", True, "")
    if ("registrations", "consult_started_at") not in existing:
        cursor.execute("ALTER TABLE registrations ADD consult_started_at DATETIME NULL")
        existing["registrations", "consult_started_at"] = ("datetime", True, "")
    record_claim_columns = {
        "status": "ENUM('draft', 'confirmed') NOT NULL DEFAULT 'confirmed'",
        "version": "INT UNSIGNED NOT NULL DEFAULT 1",
        "confirmed_at": "DATETIME NULL",
        "confirmed_by": "INT UNSIGNED NULL",
        "revision_reason": "VARCHAR(200) NULL",
        "created_at": "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP",
        "updated_at": "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP",
    }
    record_additions = [
        f"ADD {name} {definition}"
        for name, definition in record_claim_columns.items()
        if ("medical_records", name) not in existing
    ]
    if record_additions:
        cursor.execute("ALTER TABLE medical_records " + ", ".join(record_additions))
    if ("medical_records", "status") in existing:
        # Rows written by the old module were all final records; mark them confirmed.
        cursor.execute("""
            UPDATE medical_records
               SET status = 'confirmed', version = 1,
                   confirmed_at = COALESCE(confirmed_at, NOW())
             WHERE status = 'confirmed'
        """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS medical_record_revisions (
            id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
            record_id INT UNSIGNED NOT NULL,
            version INT UNSIGNED NOT NULL,
            diagnosis TEXT NOT NULL,
            prescription TEXT NOT NULL,
            revised_by INT UNSIGNED NULL,
            revised_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            reason VARCHAR(200) NOT NULL,
            CONSTRAINT uq_medical_record_revisions UNIQUE (record_id, version),
            CONSTRAINT fk_medical_record_revisions_record FOREIGN KEY (record_id)
                REFERENCES medical_records (id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """)
