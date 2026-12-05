"""Smoke test for the existing registration flow.

Run against a seeded MySQL database and a running Flask app:

    python scripts/smoke_registration.py

It verifies a successful booking, duplicate-patient rejection, and last-slot oversell
rejection. The database is expected to be freshly seeded (three demo patients).
"""
import http.cookiejar
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import mysql.connector

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:5001")


def db():
    return mysql.connector.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3307")),
        user=os.environ.get("MYSQL_USER", "hospital_app"),
        password=os.environ.get("MYSQL_PASSWORD", "hospital_test_pw"),
        database=os.environ.get("MYSQL_DATABASE", "hospital_registration"),
        charset="utf8mb4",
        autocommit=True,
    )


def scalar(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone()[0]


def find_slot(conn, min_remaining, exclude=()):
    placeholders = ""
    args = [min_remaining]
    if exclude:
        placeholders = " AND s.id NOT IN (" + ",".join(["%s"] * len(exclude)) + ")"
        args.extend(exclude)
    with conn.cursor(dictionary=True) as cur:
        cur.execute(
            """
            SELECT s.id, s.visit_date, s.remaining_slots,
                   d.name AS doctor_name, dept.name AS department_name
            FROM schedules s
            JOIN doctors d ON d.id = s.doctor_id
            JOIN departments dept ON dept.id = d.department_id
            WHERE s.visit_date >= CURRENT_DATE AND s.remaining_slots >= %s
            """ + placeholders + """
            ORDER BY s.visit_date, s.id
            LIMIT 1
            """,
            tuple(args),
        )
        return cur.fetchone()


def free_patients(conn, schedule_id, limit):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.id FROM patients p
            WHERE NOT EXISTS (
                SELECT 1 FROM registrations r
                WHERE r.patient_id = p.id AND r.schedule_id = %s
            )
            ORDER BY p.id LIMIT %s
            """,
            (schedule_id, limit),
        )
        return [row[0] for row in cur.fetchall()]


def get_token(opener, schedule_id):
    page = opener.open(
        BASE_URL + "/?schedule=" + str(schedule_id), timeout=10
    ).read().decode("utf-8")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page)
    if not match:
        raise AssertionError("CSRF token not found")
    return match.group(1)


def post_booking(opener, token, schedule_id, patient_id):
    data = urllib.parse.urlencode({
        "csrf_token": token,
        "patient_id": str(patient_id),
        "schedule": str(schedule_id),
        "department": "",
        "doctor": "",
    }).encode()
    request = urllib.request.Request(BASE_URL + "/registrations", data=data, method="POST")
    try:
        response = opener.open(request, timeout=10)
        return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")


def main():
    conn = db()
    try:
        # Case 1: a successful booking, then the same patient books the same schedule again.
        slot = find_slot(conn, 2)
        if not slot:
            raise SystemExit("No upcoming schedule with at least two remaining slots")
        patients = free_patients(conn, slot["id"], 2)
        if len(patients) < 2:
            raise SystemExit("Need two free patients for the duplicate test")

        before_remaining = scalar(conn, "SELECT remaining_slots FROM schedules WHERE id = %s", (slot["id"],))
        before_count = scalar(conn, "SELECT COUNT(*) FROM registrations WHERE schedule_id = %s", (slot["id"],))

        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        token = get_token(opener, slot["id"])
        status, body = post_booking(opener, token, slot["id"], patients[0])
        assert status == 200 and "挂号成功" in body, (status, body[:200])
        after_remaining = scalar(conn, "SELECT remaining_slots FROM schedules WHERE id = %s", (slot["id"],))
        after_count = scalar(conn, "SELECT COUNT(*) FROM registrations WHERE schedule_id = %s", (slot["id"],))
        assert after_remaining == before_remaining - 1, (before_remaining, after_remaining)
        assert after_count == before_count + 1, (before_count, after_count)
        print(f"booking OK: schedule={slot['id']} {slot['department_name']} {slot['doctor_name']} {slot['visit_date']}")
        print(f"  remaining {before_remaining} -> {after_remaining}; registrations {before_count} -> {after_count}")

        status, body = post_booking(opener, token, slot["id"], patients[0])
        assert status == 409, status
        assert "已经预约过" in body, body[:300]
        print("duplicate patient rejected: 409")

        # Case 2: fill a one-slot schedule with one patient, then try another patient.
        last_slot = find_slot(conn, 1, exclude=(slot["id"],))
        if not last_slot or last_slot["remaining_slots"] != 1:
            # Any schedule with 1 remaining is fine; re-query explicitly.
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    """
                    SELECT s.id, s.visit_date, s.remaining_slots,
                           d.name AS doctor_name, dept.name AS department_name
                    FROM schedules s
                    JOIN doctors d ON d.id = s.doctor_id
                    JOIN departments dept ON dept.id = d.department_id
                    WHERE s.visit_date >= CURRENT_DATE
                      AND s.remaining_slots = 1 AND s.id <> %s
                    ORDER BY s.visit_date, s.id LIMIT 1
                    """,
                    (slot["id"],),
                )
                last_slot = cur.fetchone()
        if not last_slot:
            raise SystemExit("No upcoming one-slot schedule for the oversell test")
        free = free_patients(conn, last_slot["id"], 2)
        if len(free) < 2:
            raise SystemExit("Need two free patients for the oversell test")

        token = get_token(opener, last_slot["id"])
        status, body = post_booking(opener, token, last_slot["id"], free[0])
        assert status == 200 and "挂号成功" in body, (status, body[:200])
        remaining = scalar(conn, "SELECT remaining_slots FROM schedules WHERE id = %s", (last_slot["id"],))
        assert remaining == 0, remaining

        status, body = post_booking(opener, token, last_slot["id"], free[1])
        assert status == 409, status
        assert "已约满" in body, body[:300]
        final_remaining = scalar(conn, "SELECT remaining_slots FROM schedules WHERE id = %s", (last_slot["id"],))
        final_count = scalar(conn, "SELECT COUNT(*) FROM registrations WHERE schedule_id = %s", (last_slot["id"],))
        assert final_remaining == 0 and final_count == 1
        print(f"oversell rejected: schedule={last_slot['id']} remaining={final_remaining}")
        print("SMOKE TEST PASSED")
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
