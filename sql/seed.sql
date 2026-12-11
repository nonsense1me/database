-- Course demo data. Import into a database dedicated to this project.
START TRANSACTION;

INSERT INTO departments (name) VALUES ('全科医学科'), ('骨科'), ('眼科'), ('儿科'), ('皮肤科')
ON DUPLICATE KEY UPDATE id = departments.id;

SET @general = (SELECT id FROM departments WHERE name = '全科医学科');
SET @orthopedics = (SELECT id FROM departments WHERE name = '骨科');
SET @ophthalmology = (SELECT id FROM departments WHERE name = '眼科');
SET @pediatrics = (SELECT id FROM departments WHERE name = '儿科');

INSERT INTO departments (name, dept_category) VALUES
    ('护理部', 'nursing'), ('药剂科', 'pharmacy'), ('检验科', 'technical'),
    ('门诊办公室', 'administration'), ('后勤保障部', 'support')
ON DUPLICATE KEY UPDATE id = departments.id;

INSERT INTO staff (staff_no, name, id_card, title, department_id, staff_category, employment_type)
SELECT demo.staff_no, demo.name, demo.id_card, demo.title, demo.department_id, 'doctor', 'contract'
FROM (
    SELECT 'D001' AS staff_no, '陈宁' AS name, 'DEMO00000000000101' AS id_card,
        '主任医师' AS title, @general AS department_id
    UNION ALL SELECT 'D002', '周晴', 'DEMO00000000000102', '主治医师', @general
    UNION ALL SELECT 'D003', '林川', 'DEMO00000000000103', '副主任医师', @orthopedics
    UNION ALL SELECT 'D004', '许安', 'DEMO00000000000104', '主治医师', @ophthalmology
    UNION ALL SELECT 'D005', '孟夏', 'DEMO00000000000105', '住院医师', @pediatrics
) AS demo
WHERE NOT EXISTS (
    SELECT 1 FROM staff AS st WHERE st.staff_no LIKE 'LEGACY-%' AND st.name = demo.name
)
ON DUPLICATE KEY UPDATE id = staff.id;

INSERT INTO staff (staff_no, name, id_card, title, department_id, staff_category, employment_type)
VALUES
    ('R001', '陆晨', 'DEMO00000000000106', '规培医师', @general, 'doctor', 'resident'),
    ('N001', '李岚', 'DEMO00000000000201', '主管护师',
     (SELECT id FROM departments WHERE name = '护理部'), 'nurse', 'established'),
    ('P001', '赵宁', 'DEMO00000000000202', '药师',
     (SELECT id FROM departments WHERE name = '药剂科'), 'pharmacist', 'contract'),
    ('T001', '郑秋', 'DEMO00000000000203', '检验技师',
     (SELECT id FROM departments WHERE name = '检验科'), 'technician', 'established'),
    ('A001', '王琳', 'DEMO00000000000204', '人事管理员',
     (SELECT id FROM departments WHERE name = '门诊办公室'), 'administration', 'established'),
    ('A002', '刘悦', 'DEMO00000000000205', '门诊挂号员',
     (SELECT id FROM departments WHERE name = '门诊办公室'), 'administration', 'contract'),
    ('S001', '方平', 'DEMO00000000000206', '设备维护员',
     (SELECT id FROM departments WHERE name = '后勤保障部'), 'support', 'contract')
ON DUPLICATE KEY UPDATE id = staff.id;

INSERT INTO doctors (staff_id, license_no, registration_fee, can_schedule)
SELECT id, CONCAT('DEMO-LICENSE-', staff_no),
    CASE staff_no WHEN 'D001' THEN 50 WHEN 'D003' THEN 35 WHEN 'R001' THEN 0 ELSE 20 END,
    staff_no <> 'R001'
FROM staff
WHERE staff_no IN ('D001', 'D002', 'D003', 'D004', 'D005', 'R001') AND staff_category = 'doctor'
ON DUPLICATE KEY UPDATE id = doctors.id;

SET @chen = (SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id
    WHERE st.staff_no = 'D001' OR (st.staff_no LIKE 'LEGACY-%' AND st.name = '陈宁') ORDER BY d.id LIMIT 1);
SET @zhou = (SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id
    WHERE st.staff_no = 'D002' OR (st.staff_no LIKE 'LEGACY-%' AND st.name = '周晴') ORDER BY d.id LIMIT 1);
SET @lin = (SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id
    WHERE st.staff_no = 'D003' OR (st.staff_no LIKE 'LEGACY-%' AND st.name = '林川') ORDER BY d.id LIMIT 1);
SET @xu = (SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id
    WHERE st.staff_no = 'D004' OR (st.staff_no LIKE 'LEGACY-%' AND st.name = '许安') ORDER BY d.id LIMIT 1);

INSERT INTO patients (name, identity_number) VALUES
    ('测试患者甲', 'DEMO00000000000001'),
    ('测试患者乙', 'DEMO00000000000002'),
    ('测试患者丙', 'DEMO00000000000003')
ON DUPLICATE KEY UPDATE id = patients.id;

-- Historical visit to illustrate the registration-to-medical-record relationship.
INSERT INTO schedules (visit_date, remaining_slots, total_slots, doctor_id, department_id)
VALUES ('2024-01-01', 0, 1, @chen, @general)
ON DUPLICATE KEY UPDATE id = schedules.id;

SET @past_schedule = (SELECT id FROM schedules WHERE doctor_id = @chen AND visit_date = '2024-01-01' AND time_slot = 'FULL');
SET @demo_patient = (SELECT id FROM patients WHERE identity_number = 'DEMO00000000000001');

INSERT INTO registrations (registered_at, status, patient_id, schedule_id, actual_fee)
SELECT '2024-01-01 09:00:00', 'completed', @demo_patient, @past_schedule, registration_fee
FROM doctors WHERE id = @chen
ON DUPLICATE KEY UPDATE id = registrations.id;

INSERT INTO medical_records (diagnosis, prescription, registration_id, doctor_id)
SELECT '模拟诊断记录', '模拟处方记录', r.id, @chen
FROM registrations AS r
WHERE r.patient_id = @demo_patient AND r.schedule_id = @past_schedule AND r.status = 'completed'
ON DUPLICATE KEY UPDATE id = medical_records.id;

-- Dates follow the day of import. Existing schedules keep their remaining quota.
INSERT INTO schedules (visit_date, remaining_slots, doctor_id, department_id)
SELECT demo.visit_date, demo.remaining_slots, d.id, st.department_id
FROM (
    SELECT CURRENT_DATE AS visit_date, 3 AS remaining_slots, @chen AS doctor_id
    UNION ALL SELECT CURRENT_DATE + INTERVAL 1 DAY, 1, @chen
    UNION ALL SELECT CURRENT_DATE + INTERVAL 1 DAY, 4, @zhou
    UNION ALL SELECT CURRENT_DATE + INTERVAL 2 DAY, 2, @lin
    UNION ALL SELECT CURRENT_DATE + INTERVAL 2 DAY, 0, @xu
) AS demo
JOIN doctors AS d ON d.id = demo.doctor_id
JOIN staff AS st ON st.id = d.staff_id
ON DUPLICATE KEY UPDATE id = schedules.id;

COMMIT;
