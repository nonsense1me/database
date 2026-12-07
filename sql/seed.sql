-- Course demo data. Import into a database dedicated to this project.
START TRANSACTION;

INSERT INTO departments (id, name) VALUES
    (1, '全科医学科'),
    (2, '骨科'),
    (3, '眼科'),
    -- 科室/医生维护演示：儿科只有一位还没排班的医生，皮肤科暂时没有医生。
    (4, '儿科'),
    (5, '皮肤科')
ON DUPLICATE KEY UPDATE id = departments.id;

INSERT INTO doctors (id, name, title, department_id) VALUES
    (1, '陈宁', '主任医师', 1),
    (2, '周晴', '主治医师', 1),
    (3, '林川', '副主任医师', 2),
    (4, '许安', '主治医师', 3),
    -- 孟夏没有排班，用来演示“无排班的医生可以更换科室”。不要给她加排班。
    (5, '孟夏', '住院医师', 4)
ON DUPLICATE KEY UPDATE id = doctors.id;

INSERT INTO patients (id, name, identity_number) VALUES
    (1, '测试患者甲', 'DEMO00000000000001'),
    (2, '测试患者乙', 'DEMO00000000000002'),
    (3, '测试患者丙', 'DEMO00000000000003')
ON DUPLICATE KEY UPDATE id = patients.id;

-- Historical visit to illustrate the registration-to-medical-record relationship.
INSERT INTO schedules (id, visit_date, remaining_slots, doctor_id)
VALUES (1, '2024-01-01', 0, 1)
ON DUPLICATE KEY UPDATE id = schedules.id;

INSERT INTO registrations (id, registered_at, status, patient_id, schedule_id)
VALUES (1, '2024-01-01 09:00:00', 'completed', 1, 1)
ON DUPLICATE KEY UPDATE id = registrations.id;

INSERT INTO medical_records (id, diagnosis, prescription, registration_id)
VALUES (1, '模拟诊断记录', '模拟处方记录', 1)
ON DUPLICATE KEY UPDATE id = medical_records.id;

-- Dates follow the day of import. Existing schedules keep their remaining quota.
SET @seed_date = CURRENT_DATE;
INSERT INTO schedules (visit_date, remaining_slots, doctor_id) VALUES
    (@seed_date, 3, 1),
    (@seed_date + INTERVAL 1 DAY, 1, 1),
    (@seed_date + INTERVAL 1 DAY, 4, 2),
    (@seed_date + INTERVAL 2 DAY, 2, 3),
    (@seed_date + INTERVAL 2 DAY, 0, 4)
ON DUPLICATE KEY UPDATE id = schedules.id;

COMMIT;
