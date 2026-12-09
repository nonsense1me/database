"""Check booking, fee snapshots, concurrent cancellation and last-slot rejection.

Run against a seeded test database and a running app. Use the registrar
credentials in SMOKE_REGISTRAR_USERNAME and SMOKE_REGISTRAR_PASSWORD.
"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import mysql.connector

from smoke_session import Session


def find_slot(cursor, comparison, minimum):
    cursor.execute(
        f"""
        SELECT s.id, s.remaining_slots, d.registration_fee
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN staff AS st ON st.id = d.staff_id
        JOIN departments AS dept ON dept.id = s.department_id
        WHERE TIMESTAMP(s.visit_date, CASE s.time_slot WHEN 'PM' THEN '13:00:00' ELSE '08:00:00' END) > NOW() + INTERVAL 120 MINUTE AND s.remaining_slots {comparison} %s
          AND d.can_schedule AND st.status = 'active' AND st.staff_category = 'doctor'
          AND st.employment_type NOT IN ('resident', 'intern')
          AND dept.status = 'active' AND st.department_id = s.department_id
          AND (SELECT COUNT(*) FROM patients AS p WHERE NOT EXISTS (
            SELECT 1 FROM registrations AS r WHERE r.schedule_id = s.id AND r.effective_patient_id = p.id
          )) >= 2
        ORDER BY s.visit_date, s.id LIMIT 1
        """,
        (minimum,),
    )
    slot = cursor.fetchone()
    assert slot, f"No schedule with remaining slots {comparison} {minimum} and two free patients"
    return slot, ensure_free_patients(cursor, slot["id"], 2)


def ensure_free_patients(cursor, schedule_id, count):
    """返回 count 个在该排班当天/科室没有有效预约的患者，不够就新建。"""
    cursor.execute(
        "SELECT visit_date, department_id FROM schedules WHERE id = %s", (schedule_id,)
    )
    slot = cursor.fetchone()
    cursor.execute(
        """
        SELECT p.id FROM patients AS p
        WHERE NOT EXISTS (
            SELECT 1 FROM registrations AS r
            JOIN schedules AS s ON s.id = r.schedule_id
            WHERE r.patient_id = p.id AND r.status NOT IN ('cancelled', 'no_show')
              AND s.visit_date = %s AND s.department_id = %s
        )
        AND NOT EXISTS (
            SELECT 1 FROM registrations AS r2
            WHERE r2.schedule_id = %s AND r2.effective_patient_id = p.id
        )
        AND (
            SELECT COUNT(*) FROM registrations AS r3
            WHERE r3.patient_id = p.id AND r3.status = 'cancelled'
              AND r3.registered_at >= NOW() - INTERVAL 7 DAY
        ) < 3
        ORDER BY p.id LIMIT %s
        """,
        (slot["visit_date"], slot["department_id"], schedule_id, count),
    )
    ids = [row["id"] for row in cursor.fetchall()]
    while len(ids) < count:
        identity = "DEMO" + uuid.uuid4().hex[:14].upper()
        cursor.execute(
            "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
            ("冒烟患者", identity),
        )
        ids.append(cursor.lastrowid)
    return ids


def remaining(cursor, schedule_id):
    cursor.execute("SELECT remaining_slots FROM schedules WHERE id = %s", (schedule_id,))
    return cursor.fetchone()["remaining_slots"]


def book(session, cursor, slot, patient):
    token = session.csrf_token(f"/booking?schedule={slot['id']}")
    status, _ = session.post("/registrations", {"csrf_token": token, "schedule": slot["id"], "patient_id": patient})
    assert status == 303, f"Booking returned HTTP {status}"
    cursor.execute(
        "SELECT id, actual_fee FROM registrations WHERE schedule_id = %s AND effective_patient_id = %s",
        (slot["id"], patient),
    )
    registration = cursor.fetchone()
    assert registration and registration["actual_fee"] == slot["registration_fee"]
    assert remaining(cursor, slot["id"]) == slot["remaining_slots"] - 1
    return registration["id"], token


def main():
    registrar = Session().login("registrar")
    other = Session().login("registrar")
    with mysql.connector.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "hospital_app"),
        password=os.environ.get("MYSQL_PASSWORD", ""),
        database=os.environ.get("MYSQL_DATABASE", "hospital_registration"),
        charset="utf8mb4", autocommit=True,
    ) as conn, conn.cursor(dictionary=True) as cursor:
        slot, patients = find_slot(cursor, ">=", 2)
        registration_id, token = book(registrar, cursor, slot, patients[0])
        status, body = registrar.post("/registrations", {
            "csrf_token": token, "schedule": slot["id"], "patient_id": patients[0],
        })
        assert status == 409 and "已经预约过" in body
        print("Booking, fee snapshot and duplicate rejection passed")

        cancel_path = f"/registrations/{registration_id}/cancel"
        barrier = Barrier(2)

        def cancel(session):
            csrf = session.csrf_token("/registrations")
            barrier.wait(timeout=15)
            return session.post(cancel_path, {"csrf_token": csrf})[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(cancel, (registrar, other))) == [303, 409]
        assert remaining(cursor, slot["id"]) == slot["remaining_slots"]
        cursor.execute("SELECT status FROM registrations WHERE id = %s", (registration_id,))
        assert cursor.fetchone()["status"] == "cancelled"
        print("Concurrent cancellation passed, exactly one slot restored")

        last, patients = find_slot(cursor, "=", 1)
        registration_id, token = book(registrar, cursor, last, patients[0])
        status, body = registrar.post("/registrations", {
            "csrf_token": token, "schedule": last["id"], "patient_id": patients[1],
        })
        assert status == 409 and "已约满" in body
        assert remaining(cursor, last["id"]) == 0
        status, _ = registrar.post(f"/registrations/{registration_id}/cancel", {"csrf_token": token})
        assert status == 303 and remaining(cursor, last["id"]) == 1
        print("Oversell rejection passed")


if __name__ == "__main__":
    main()
