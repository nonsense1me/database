-- Read-only. Run the first three queries before and after migration.
SELECT a.id, a.role
FROM sys_accounts AS a
LEFT JOIN patients AS p ON p.id = a.patient_id
LEFT JOIN staff AS st ON st.id = a.staff_id
LEFT JOIN doctors AS d ON d.staff_id = st.id
WHERE (a.role = 'patient' AND (p.id IS NULL OR a.staff_id IS NOT NULL))
   OR (a.role <> 'patient' AND (st.id IS NULL OR a.patient_id IS NOT NULL))
   OR (a.role = 'doctor' AND (d.id IS NULL OR st.staff_category <> 'doctor'));

SELECT 'departments' AS table_name, COUNT(*) AS row_count FROM departments
UNION ALL SELECT 'staff', COUNT(*) FROM staff
UNION ALL SELECT 'doctors', COUNT(*) FROM doctors
UNION ALL SELECT 'schedules', COUNT(*) FROM schedules
UNION ALL SELECT 'patients', COUNT(*) FROM patients
UNION ALL SELECT 'registrations', COUNT(*) FROM registrations
UNION ALL SELECT 'medical_records', COUNT(*) FROM medical_records
UNION ALL SELECT 'sys_accounts', COUNT(*) FROM sys_accounts;

SELECT status, COUNT(*) AS row_count FROM registrations GROUP BY status ORDER BY status;

-- After migration this query must return zero rows. Compare the original
-- schedule IDs and remaining_slots independently against the backup.
SELECT s.id, s.total_slots, s.remaining_slots, COALESCE(o.occupied, 0) AS occupied
FROM schedules AS s
LEFT JOIN (
    SELECT schedule_id, COUNT(*) AS occupied
    FROM registrations
    WHERE slot_released = FALSE
    GROUP BY schedule_id
) AS o ON o.schedule_id = s.id
WHERE s.total_slots <> s.remaining_slots + COALESCE(o.occupied, 0);
