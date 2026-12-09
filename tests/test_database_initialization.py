from datetime import date

import pytest
from mysql.connector import Error, errorcode

from helpers import clear, execute, row, scalar


@pytest.mark.parametrize(
    ("doctor_id", "visit_date", "remaining_slots", "expected_errors"),
    [
        (
            999999,
            date(2030, 1, 1),
            1,
            (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2),
        ),
        (1, date(2030, 1, 1), -1, (errorcode.ER_CHECK_CONSTRAINT_VIOLATED,)),
    ],
)
def test_database_enforces_schedule_constraints(seed, doctor_id, visit_date, remaining_slots, expected_errors):
    with pytest.raises(Error) as exc:
        execute(
            seed,
            "INSERT INTO schedules (doctor_id, visit_date, remaining_slots, department_id) VALUES (%s, %s, %s, 1)",
            (doctor_id, visit_date, remaining_slots),
        )
    assert exc.value.errno in expected_errors


def test_reimport_preserves_existing_data_and_resolves_demo_foreign_keys(app, db_conn):
    clear(db_conn)
    execute(
        db_conn,
        """INSERT INTO departments (id, name)
           VALUES (1, '测试科室'), (4, '已有科室'), (5, '另一个已有科室'), (11, '全科医学科')""",
    )
    execute(
        db_conn,
        """INSERT INTO staff (id, staff_no, name, title, department_id, staff_category, employment_type)
           VALUES (1, 'TEST-1', '陈宁', '测试医生', 1, 'doctor', 'contract'),
                  (5, 'TEST-5', '已有医生', '已有职称', 4, 'doctor', 'contract'),
                  (11, 'D001', '陈宁', '已维护职称', 11, 'doctor', 'contract')""",
    )
    execute(db_conn, "INSERT INTO doctors (id, staff_id) VALUES (1, 1), (5, 5), (11, 11)")
    execute(db_conn, "INSERT INTO patients (id, name, identity_number) VALUES (1, '已有患者', 'DEMO00000000000099')")
    execute(db_conn, "INSERT INTO schedules (id, doctor_id, visit_date, remaining_slots, department_id) VALUES (1, 1, '2024-01-01', 5, 1)")
    execute(db_conn, "INSERT INTO registrations (id, patient_id, schedule_id, status) VALUES (1, 1, 1, 'completed')")
    execute(db_conn, "INSERT INTO medical_records (id, registration_id, diagnosis, prescription) VALUES (1, 1, '已有诊断', '已有处方')")

    runner = app.test_cli_runner()
    result = runner.invoke(args=["init-db", "--seed"])
    assert result.exit_code == 0, result.output
    demo_doctor = row(
        db_conn,
        """SELECT d.id, dep.name AS department_name
           FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id JOIN departments AS dep ON dep.id = st.department_id
           WHERE st.name = '孟夏'""",
    )
    assert demo_doctor["department_name"] == "儿科"
    assert scalar(db_conn, "SELECT COUNT(*) FROM schedules WHERE doctor_id = %s", (demo_doctor["id"],)) == 0
    execute(
        db_conn,
        "UPDATE staff SET department_id = (SELECT id FROM departments WHERE name = '皮肤科') WHERE staff_no = 'D005'",
    )
    execute(db_conn, "UPDATE schedules SET remaining_slots = 0 WHERE doctor_id = 11 AND visit_date = CURRENT_DATE + INTERVAL 1 DAY")
    result = runner.invoke(args=["init-db", "--seed"])
    assert result.exit_code == 0, result.output

    assert scalar(db_conn, "SELECT COUNT(*) FROM doctors") == 8
    assert scalar(db_conn, "SELECT name FROM departments WHERE id = 4") == "已有科室"
    assert scalar(db_conn, "SELECT name FROM staff WHERE id = 5") == "已有医生"
    assert scalar(db_conn, "SELECT COUNT(*) FROM staff WHERE name = '孟夏'") == 1
    assert scalar(
        db_conn,
        "SELECT dep.name FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id JOIN departments AS dep ON dep.id = st.department_id WHERE d.id = %s",
        (demo_doctor["id"],),
    ) == "皮肤科"
    assert scalar(db_conn, "SELECT title FROM staff WHERE id = 11") == "已维护职称"
    assert scalar(db_conn, "SELECT COUNT(*) FROM schedules") == 7
    assert scalar(db_conn, "SELECT remaining_slots FROM schedules WHERE id = 1") == 5
    assert scalar(db_conn, "SELECT remaining_slots FROM schedules WHERE doctor_id = 11 AND visit_date = CURRENT_DATE + INTERVAL 1 DAY") == 0
    assert scalar(db_conn, "SELECT COUNT(*) FROM medical_records") == 2
    assert scalar(db_conn, "SELECT diagnosis FROM medical_records WHERE id = 1") == "已有诊断"
    assert row(
        db_conn,
        """SELECT r.status, s.doctor_id, s.visit_date, m.diagnosis
           FROM patients AS p
           JOIN registrations AS r ON r.patient_id = p.id
           JOIN schedules AS s ON s.id = r.schedule_id
           JOIN medical_records AS m ON m.registration_id = r.id
           WHERE p.identity_number = 'DEMO00000000000001'""",
    ) == {"status": "completed", "doctor_id": 11, "visit_date": date(2024, 1, 1), "diagnosis": "模拟诊断记录"}
