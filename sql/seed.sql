-- Course demo data. Import into a database dedicated to this project.
START TRANSACTION;

INSERT INTO departments (name) VALUES ('全科医学科'), ('骨科'), ('眼科'), ('儿科'), ('皮肤科')
ON DUPLICATE KEY UPDATE id = departments.id;

SET @general = (SELECT id FROM departments WHERE name = '全科医学科');
SET @orthopedics = (SELECT id FROM departments WHERE name = '骨科');
SET @ophthalmology = (SELECT id FROM departments WHERE name = '眼科');
SET @pediatrics = (SELECT id FROM departments WHERE name = '儿科');

INSERT INTO doctors (name, title, department_id)
SELECT demo.name, demo.title, demo.department_id
FROM (
    SELECT 1 AS position, '陈宁' AS name, '主任医师' AS title, @general AS department_id
    UNION ALL SELECT 2, '周晴', '主治医师', @general
    UNION ALL SELECT 3, '林川', '副主任医师', @orthopedics
    UNION ALL SELECT 4, '许安', '主治医师', @ophthalmology
) AS demo
WHERE NOT EXISTS (
    SELECT 1 FROM doctors AS d
    WHERE d.department_id = demo.department_id AND d.name = demo.name
)
ORDER BY demo.position;

-- Keep the doctor available for the department-transfer demo without adding a schedule.
-- A reseed also preserves a transfer that has already been made in the demo.
INSERT INTO doctors (name, title, department_id)
SELECT '孟夏', '住院医师', @pediatrics
WHERE NOT EXISTS (SELECT 1 FROM doctors AS d WHERE d.name = '孟夏');

SET @chen = (SELECT MIN(id) FROM doctors WHERE department_id = @general AND name = '陈宁');
SET @zhou = (SELECT MIN(id) FROM doctors WHERE department_id = @general AND name = '周晴');
SET @lin = (SELECT MIN(id) FROM doctors WHERE department_id = @orthopedics AND name = '林川');
SET @xu = (SELECT MIN(id) FROM doctors WHERE department_id = @ophthalmology AND name = '许安');

INSERT INTO patients (name, identity_number) VALUES
    ('测试患者甲', 'DEMO00000000000001'),
    ('测试患者乙', 'DEMO00000000000002'),
    ('测试患者丙', 'DEMO00000000000003')
ON DUPLICATE KEY UPDATE id = patients.id;

-- Historical visit to illustrate the registration-to-medical-record relationship.
INSERT INTO schedules (visit_date, remaining_slots, doctor_id)
VALUES ('2024-01-01', 0, @chen)
ON DUPLICATE KEY UPDATE id = schedules.id;

SET @past_schedule = (SELECT id FROM schedules WHERE doctor_id = @chen AND visit_date = '2024-01-01');
SET @demo_patient = (SELECT id FROM patients WHERE identity_number = 'DEMO00000000000001');

INSERT INTO registrations (registered_at, status, patient_id, schedule_id)
VALUES ('2024-01-01 09:00:00', 'completed', @demo_patient, @past_schedule)
ON DUPLICATE KEY UPDATE id = registrations.id;

INSERT INTO medical_records (diagnosis, prescription, registration_id)
SELECT '模拟诊断记录', '模拟处方记录', r.id
FROM registrations AS r
WHERE r.patient_id = @demo_patient AND r.schedule_id = @past_schedule AND r.status = 'completed'
ON DUPLICATE KEY UPDATE id = medical_records.id;

-- Dates follow the day of import. Existing schedules keep their remaining quota.
SET @seed_date = CURRENT_DATE;
INSERT INTO schedules (visit_date, remaining_slots, doctor_id) VALUES
    (@seed_date, 3, @chen),
    (@seed_date + INTERVAL 1 DAY, 1, @chen),
    (@seed_date + INTERVAL 1 DAY, 4, @zhou),
    (@seed_date + INTERVAL 2 DAY, 2, @lin),
    (@seed_date + INTERVAL 2 DAY, 0, @xu)
ON DUPLICATE KEY UPDATE id = schedules.id;

COMMIT;
