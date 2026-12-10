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
    status ENUM('open', 'suspended', 'closed') NOT NULL DEFAULT 'open',
    suspend_reason VARCHAR(200),
    doctor_id INT UNSIGNED NOT NULL,
    department_id INT UNSIGNED NOT NULL,
    CONSTRAINT uq_schedules_doctor_date_slot UNIQUE (doctor_id, visit_date, time_slot),
    CONSTRAINT ck_schedules_nonnegative CHECK (remaining_slots >= 0),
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
    unfrozen_at DATETIME,
    unfrozen_by INT UNSIGNED,
    unfreeze_reason VARCHAR(200),
    CONSTRAINT uq_patients_identity_number UNIQUE (identity_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS registrations (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    registered_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status ENUM('booked', 'checked_in', 'completed', 'cancelled', 'no_show', 'missed')
        NOT NULL DEFAULT 'booked',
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
    patient_id INT UNSIGNED NOT NULL,
    schedule_id INT UNSIGNED NOT NULL,
    effective_patient_id INT UNSIGNED GENERATED ALWAYS AS (
        CASE WHEN status NOT IN ('cancelled', 'no_show') THEN patient_id END
    ) VIRTUAL,
    CONSTRAINT uq_registrations_effective UNIQUE (schedule_id, effective_patient_id),
    CONSTRAINT uq_registrations_checkin_code UNIQUE (checkin_code),
    CONSTRAINT uq_registrations_queue UNIQUE (schedule_id, queue_no),
    CONSTRAINT fk_registrations_confirm_doctor FOREIGN KEY (confirm_doctor_id) REFERENCES doctors (id),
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
    password_hash VARCHAR(255) NOT NULL,
    role ENUM('admin', 'registrar', 'doctor', 'patient') NOT NULL,
    CONSTRAINT fk_accounts_staff FOREIGN KEY (staff_id) REFERENCES staff (id),
    CONSTRAINT fk_accounts_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
    CONSTRAINT ck_accounts_owner CHECK (
        (role = 'patient' AND patient_id IS NOT NULL AND staff_id IS NULL)
        OR (role <> 'patient' AND staff_id IS NOT NULL AND patient_id IS NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
