CREATE TABLE IF NOT EXISTS departments (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(60) NOT NULL,
    dept_category ENUM('clinical', 'nursing', 'pharmacy', 'technical', 'administration', 'support') NOT NULL DEFAULT 'clinical',
    status ENUM('active', 'inactive') NOT NULL DEFAULT 'active',
    CONSTRAINT uq_departments_name UNIQUE (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS staff (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    staff_no VARCHAR(32) NOT NULL UNIQUE,
    name VARCHAR(60) NOT NULL,
    id_card CHAR(18) CHARACTER SET ascii COLLATE ascii_bin UNIQUE,
    department_id INT UNSIGNED NOT NULL,
    staff_category ENUM('doctor', 'nurse', 'pharmacist', 'technician', 'administration', 'support') NOT NULL,
    title VARCHAR(60) NOT NULL,
    employment_type ENUM('established', 'contract', 'resident', 'intern') NOT NULL,
    status ENUM('active', 'on_leave', 'departed') NOT NULL DEFAULT 'active',
    CONSTRAINT fk_staff_department FOREIGN KEY (department_id) REFERENCES departments (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS doctors (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    staff_id INT UNSIGNED NOT NULL UNIQUE,
    license_no VARCHAR(40) UNIQUE,
    registration_fee DECIMAL(8,2) NOT NULL DEFAULT 0,
    can_schedule BOOLEAN NOT NULL DEFAULT TRUE,
    can_sign_record BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT ck_doctors_fee CHECK (registration_fee >= 0),
    CONSTRAINT fk_doctors_staff FOREIGN KEY (staff_id) REFERENCES staff (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS schedules (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    visit_date DATE NOT NULL,
    time_slot ENUM('AM', 'PM', 'FULL') NOT NULL DEFAULT 'FULL',
    remaining_slots INT NOT NULL,
    total_slots BIGINT NOT NULL DEFAULT (remaining_slots),
    room VARCHAR(80),
    start_time TIME,
    end_time TIME,
    registration_fee DECIMAL(8,2),
    release_time DATETIME,
    booking_deadline DATETIME,
    status ENUM('open', 'closed', 'suspended') NOT NULL DEFAULT 'open',
    suspend_reason VARCHAR(255),
    next_queue_no INT UNSIGNED NOT NULL DEFAULT 0,
    doctor_id INT UNSIGNED NOT NULL,
    department_id INT UNSIGNED NOT NULL,
    CONSTRAINT uq_schedules_doctor_date_slot UNIQUE (doctor_id, visit_date, time_slot),
    CONSTRAINT ck_schedules_nonnegative CHECK (remaining_slots >= 0),
    CONSTRAINT ck_schedules_capacity CHECK (total_slots >= 0),
    CONSTRAINT fk_schedules_doctor FOREIGN KEY (doctor_id) REFERENCES doctors (id),
    CONSTRAINT fk_schedules_department FOREIGN KEY (department_id) REFERENCES departments (id),
    INDEX ix_schedules_visit_date (visit_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS patients (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(60) NOT NULL,
    identity_number CHAR(18) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    phone_number VARCHAR(16) CHARACTER SET ascii,
    verification_status ENUM('verified', 'online_unverified') NOT NULL DEFAULT 'verified',
    no_show_count INT UNSIGNED NOT NULL DEFAULT 0,
    booking_banned_until DATETIME,
    unfrozen_at DATETIME,
    unfrozen_by INT UNSIGNED,
    unfreeze_reason VARCHAR(200),
    CONSTRAINT uq_patients_identity_number UNIQUE (identity_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS registrations (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    registered_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status ENUM('booked', 'completed', 'cancelled', 'checked_in', 'in_consultation', 'no_show', 'pending_pay', 'missed')
        NOT NULL DEFAULT 'booked',
    booking_no VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin,
    checkin_code CHAR(12) CHARACTER SET ascii COLLATE ascii_bin,
    booking_type ENUM('advance', 'same_day'),
    queue_no INT UNSIGNED,
    is_missed_call BOOLEAN NOT NULL DEFAULT FALSE,
    missed_call_count INT UNSIGNED NOT NULL DEFAULT 0,
    checked_in_at DATETIME,
    consult_started_at DATETIME,
    completed_at DATETIME,
    cancel_reason VARCHAR(255),
    cancelled_by_reason ENUM('user', 'counter', 'suspended', 'no_show'),
    cancelled_at DATETIME,
    cancelled_by INT UNSIGNED,
    slot_released BOOLEAN NOT NULL DEFAULT FALSE,
    no_show_at DATETIME,
    actual_fee DECIMAL(8,2),
    checkin_code CHAR(12) CHARACTER SET ascii,
    checked_in_at DATETIME,
    queue_no INT UNSIGNED,
    missed_at DATETIME,
    no_show_at DATETIME,
    status_changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status_changed_by INT UNSIGNED,
    confirm_doctor_id INT UNSIGNED,
    consult_started_at DATETIME NULL,
    cancelled_by_reason ENUM('user', 'counter', 'suspended', 'no_show'),
    cancel_reason VARCHAR(200),
    cancelled_doctor_id INT UNSIGNED,
    cancelled_department_id INT UNSIGNED,
    cancelled_visit_date DATE,
    cancelled_time_slot ENUM('AM', 'PM', 'FULL'),
    cancelled_by_reason ENUM('user', 'counter', 'suspended', 'no_show'),
    status_changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status_changed_by INT UNSIGNED,
    confirm_doctor_id INT UNSIGNED,
    patient_id INT UNSIGNED NOT NULL,
    schedule_id INT UNSIGNED NOT NULL,
    active_booking_flag TINYINT GENERATED ALWAYS AS (
        CASE WHEN status IN ('booked', 'checked_in', 'in_consultation', 'completed', 'pending_pay', 'missed') THEN 1 END
    ) VIRTUAL,
    CONSTRAINT uq_registrations_effective UNIQUE (schedule_id, patient_id, active_booking_flag),
    CONSTRAINT fk_registrations_confirm_doctor FOREIGN KEY (confirm_doctor_id) REFERENCES doctors (id),
    CONSTRAINT uq_registrations_booking_no UNIQUE (booking_no),
    CONSTRAINT uq_schedule_checkin_code UNIQUE (schedule_id, checkin_code),
    CONSTRAINT uq_schedule_queue_no UNIQUE (schedule_id, queue_no),
    CONSTRAINT ck_registrations_fee CHECK (actual_fee >= 0),
    CONSTRAINT fk_registrations_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
    CONSTRAINT fk_registrations_schedule FOREIGN KEY (schedule_id) REFERENCES schedules (id),
    CONSTRAINT fk_cancelled_doctor FOREIGN KEY (cancelled_doctor_id) REFERENCES doctors (id),
    CONSTRAINT fk_cancelled_department FOREIGN KEY (cancelled_department_id) REFERENCES departments (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS medical_records (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    diagnosis TEXT NOT NULL,
    prescription TEXT NOT NULL,
    registration_id INT UNSIGNED NOT NULL,
    doctor_id INT UNSIGNED,
    chief_complaint TEXT,
    status ENUM('draft', 'confirmed') NOT NULL DEFAULT 'confirmed',
    version INT UNSIGNED NOT NULL DEFAULT 1,
    confirmed_at DATETIME NULL,
    confirmed_by INT UNSIGNED NULL,
    revision_reason VARCHAR(200) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT uq_medical_records_registration UNIQUE (registration_id),
    CONSTRAINT fk_medical_records_registration FOREIGN KEY (registration_id) REFERENCES registrations (id),
    CONSTRAINT fk_medical_records_doctor FOREIGN KEY (doctor_id) REFERENCES doctors (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Immutable snapshots of every confirmed version that was superseded by a revision.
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS sys_accounts (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    staff_id INT UNSIGNED UNIQUE,
    patient_id INT UNSIGNED UNIQUE,
    username VARCHAR(60) NOT NULL UNIQUE,
    password_hash VARCHAR(255),
    role ENUM('admin', 'registrar', 'doctor', 'patient') NOT NULL,
    account_status ENUM('pending_activation', 'active', 'disabled') NOT NULL DEFAULT 'active',
    session_version INT UNSIGNED NOT NULL DEFAULT 1,
    CONSTRAINT ck_active_account_password CHECK (account_status <> 'active' OR password_hash IS NOT NULL),
    CONSTRAINT fk_accounts_staff FOREIGN KEY (staff_id) REFERENCES staff (id),
    CONSTRAINT fk_accounts_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
    CONSTRAINT ck_accounts_owner CHECK (
        (role = 'patient' AND patient_id IS NOT NULL AND staff_id IS NULL)
        OR (role <> 'patient' AND staff_id IS NOT NULL AND patient_id IS NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS account_tokens (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id INT UNSIGNED,
    patient_id INT UNSIGNED,
    kind ENUM('activate', 'reset') NOT NULL,
    selector_digest BINARY(32) NOT NULL UNIQUE,
    digest BINARY(32) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    used_at DATETIME(6),
    revoked_at DATETIME(6),
    failed_attempts SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    CONSTRAINT ck_token_owner CHECK (
        (account_id IS NOT NULL AND patient_id IS NULL)
        OR (account_id IS NULL AND patient_id IS NOT NULL AND kind = 'activate')
    ),
    CONSTRAINT fk_tokens_account FOREIGN KEY (account_id) REFERENCES sys_accounts (id) ON DELETE CASCADE,
    CONSTRAINT fk_tokens_patient FOREIGN KEY (patient_id) REFERENCES patients (id) ON DELETE CASCADE,
    INDEX ix_tokens_account_kind (account_id, kind),
    INDEX ix_tokens_patient_kind (patient_id, kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    actor_account_id INT UNSIGNED,
    actor_role ENUM('admin', 'registrar', 'doctor', 'patient', 'system') NOT NULL,
    action VARCHAR(60) NOT NULL,
    target_type VARCHAR(42) NOT NULL,
    target_id BIGINT UNSIGNED NOT NULL,
    reason VARCHAR(255),
    details JSON,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    INDEX ix_audit_target (target_type, target_id, id),
    INDEX ix_audit_actor (actor_account_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS registration_events (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    registration_id INT UNSIGNED NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    from_status VARCHAR(24),
    to_status VARCHAR(24),
    actor_account_id INT UNSIGNED,
    reason VARCHAR(255),
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    CONSTRAINT fk_events_registration FOREIGN KEY (registration_id) REFERENCES registrations (id),
    INDEX ix_events_registration (registration_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS medical_record_revisions (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    record_id INT UNSIGNED NOT NULL,
    version INT UNSIGNED NOT NULL,
    diagnosis TEXT NOT NULL,
    prescription TEXT NOT NULL,
    chief_complaint TEXT,
    revised_by INT UNSIGNED,
    revised_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    reason VARCHAR(255) NOT NULL,
    CONSTRAINT fk_revisions_record FOREIGN KEY (record_id) REFERENCES medical_records (id),
    CONSTRAINT uq_record_revision UNIQUE (record_id, version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS patient_notifications (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    patient_id INT UNSIGNED NOT NULL,
    registration_id INT UNSIGNED NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    read_at DATETIME(6),
    CONSTRAINT fk_notifications_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
    CONSTRAINT fk_notifications_registration FOREIGN KEY (registration_id) REFERENCES registrations (id),
    CONSTRAINT uq_notification_event UNIQUE (registration_id, event_type),
    INDEX ix_notifications_patient (patient_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
