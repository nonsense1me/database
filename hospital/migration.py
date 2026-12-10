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
    if ("patients", "unfrozen_at") not in columns:
        cursor.execute("""
            ALTER TABLE patients
                ADD unfrozen_at DATETIME,
                ADD unfrozen_by INT UNSIGNED,
                ADD unfreeze_reason VARCHAR(200)
        """)
    if ("patients", "phone_number") not in columns:
        cursor.execute("ALTER TABLE patients ADD phone_number VARCHAR(16) CHARACTER SET ascii")
    if ("patients", "verification_status") not in columns:
        cursor.execute("""
            ALTER TABLE patients
            ADD verification_status ENUM('verified', 'online_unverified') NOT NULL DEFAULT 'verified'
        """)

    if ("schedules", "status") not in columns:
        cursor.execute("""
            ALTER TABLE schedules
                ADD status ENUM('open', 'suspended', 'closed') NOT NULL DEFAULT 'open',
                ADD suspend_reason VARCHAR(200)
        """)
    if ("registrations", "cancel_reason") not in columns:
        cursor.execute("ALTER TABLE registrations ADD cancel_reason VARCHAR(200)")
    if ("registrations", "checkin_code") not in columns:
        cursor.execute("""
            ALTER TABLE registrations
                MODIFY status ENUM('booked', 'checked_in', 'completed', 'cancelled', 'no_show', 'missed')
                    NOT NULL DEFAULT 'booked',
                ADD checkin_code CHAR(12) CHARACTER SET ascii,
                ADD checked_in_at DATETIME,
                ADD queue_no INT UNSIGNED,
                ADD missed_at DATETIME,
                ADD no_show_at DATETIME,
                ADD status_changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                ADD status_changed_by INT UNSIGNED,
                ADD confirm_doctor_id INT UNSIGNED,
                ADD cancelled_by_reason ENUM('user', 'counter', 'suspended', 'no_show'),
                ADD CONSTRAINT uq_registrations_checkin_code UNIQUE (checkin_code),
                ADD CONSTRAINT uq_registrations_queue UNIQUE (schedule_id, queue_no),
                ADD CONSTRAINT fk_registrations_confirm_doctor FOREIGN KEY (confirm_doctor_id) REFERENCES doctors (id)
        """)
        cursor.execute('ALTER TABLE registrations DROP INDEX uq_registrations_effective')
        cursor.execute('ALTER TABLE registrations DROP COLUMN effective_patient_id')
        cursor.execute("""
            ALTER TABLE registrations
                ADD effective_patient_id INT UNSIGNED GENERATED ALWAYS AS (
                    CASE WHEN status NOT IN ('cancelled', 'no_show') THEN patient_id END
                ) VIRTUAL,
                ADD CONSTRAINT uq_registrations_effective UNIQUE (schedule_id, effective_patient_id)
        """)

    # —— 何欣忆 Q1–Q5：医生工作台、草稿/确认与修订留痕 ——
    if ("doctors", "can_sign_record") not in columns:
        cursor.execute("ALTER TABLE doctors ADD can_sign_record BOOLEAN NOT NULL DEFAULT TRUE")
    if ("registrations", "consult_started_at") not in columns:
        cursor.execute("ALTER TABLE registrations ADD consult_started_at DATETIME NULL")
    if ("medical_records", "status") not in columns:
        cursor.execute("""
            ALTER TABLE medical_records
                ADD status ENUM('draft', 'confirmed') NOT NULL DEFAULT 'confirmed',
                ADD version INT UNSIGNED NOT NULL DEFAULT 1,
                ADD confirmed_at DATETIME NULL,
                ADD confirmed_by INT UNSIGNED NULL,
                ADD revision_reason VARCHAR(200) NULL,
                ADD created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                ADD updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
        """)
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
