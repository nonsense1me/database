CREATE TABLE IF NOT EXISTS departments (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(60) NOT NULL,
    CONSTRAINT uq_departments_name UNIQUE (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS doctors (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(60) NOT NULL,
    title VARCHAR(60) NOT NULL,
    department_id INT UNSIGNED NOT NULL,
    CONSTRAINT fk_doctors_department FOREIGN KEY (department_id) REFERENCES departments (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS schedules (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    visit_date DATE NOT NULL,
    remaining_slots INT NOT NULL,
    doctor_id INT UNSIGNED NOT NULL,
    CONSTRAINT uq_schedules_doctor_date UNIQUE (doctor_id, visit_date),
    CONSTRAINT ck_schedules_nonnegative CHECK (remaining_slots >= 0),
    CONSTRAINT fk_schedules_doctor FOREIGN KEY (doctor_id) REFERENCES doctors (id),
    INDEX ix_schedules_visit_date (visit_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS patients (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(60) NOT NULL,
    identity_number CHAR(18) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    CONSTRAINT uq_patients_identity_number UNIQUE (identity_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS registrations (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    registered_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status ENUM('booked', 'completed') NOT NULL DEFAULT 'booked',
    patient_id INT UNSIGNED NOT NULL,
    schedule_id INT UNSIGNED NOT NULL,
    CONSTRAINT uq_registrations_patient_schedule UNIQUE (patient_id, schedule_id),
    CONSTRAINT fk_registrations_patient FOREIGN KEY (patient_id) REFERENCES patients (id),
    CONSTRAINT fk_registrations_schedule FOREIGN KEY (schedule_id) REFERENCES schedules (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS medical_records (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    diagnosis TEXT NOT NULL,
    prescription TEXT NOT NULL,
    registration_id INT UNSIGNED NOT NULL,
    CONSTRAINT uq_medical_records_registration UNIQUE (registration_id),
    CONSTRAINT fk_medical_records_registration FOREIGN KEY (registration_id) REFERENCES registrations (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
