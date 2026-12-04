r"""End-to-end smoke test for the medical record module.

Flow: pick an available schedule, book it through the real form (CSRF, cookies,
303 redirect), open the medical record page, write the record, read it back, and
confirm that a second record is refused.

    .\.venv\Scripts\python.exe scripts\smoke_medical_record.py

Requires a running app (BASE_URL) and a seeded database. Every run consumes one
slot from the chosen schedule, so re-run `flask --app hospital init-db --seed`
when the demo data runs out.
"""
import http.cookiejar
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import mysql.connector

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:5000").rstrip("/")
CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
FORM_PATTERN = re.compile(r'<textarea[^>]*name="diagnosis"')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class Session:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            NoRedirect(),
        )

    def get(self, path):
        return self._request(path)

    def post(self, path, data):
        payload = urllib.parse.urlencode(data).encode("utf-8")
        return self._request(path, payload)

    def _request(self, path, payload=None):
        request = urllib.request.Request(BASE_URL + path, data=payload)
        try:
            with self.opener.open(request, timeout=15) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def csrf_token(self, path):
        status, body = self.get(path)
        assert status == 200, "GET {} returned {}".format(path, status)
        match = CSRF_PATTERN.search(body)
        assert match, "no CSRF token in {}".format(path)
        return match.group(1)


def db():
    return mysql.connector.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "hospital_app"),
        password=os.environ.get("MYSQL_PASSWORD", ""),
        database=os.environ.get("MYSQL_DATABASE", "hospital_registration"),
        charset="utf8mb4",
        autocommit=True,
    )


def one(conn, sql, args=()):
    with conn.cursor(dictionary=True) as cursor:
        cursor.execute(sql, args)
        return cursor.fetchone()


def main():
    conn = db()
    slot = one(
        conn,
        """
        SELECT s.id, s.visit_date, s.remaining_slots,
               d.name AS doctor_name, dept.name AS department_name
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN departments AS dept ON dept.id = d.department_id
        WHERE s.visit_date >= CURRENT_DATE AND s.remaining_slots > 0
        ORDER BY s.visit_date, s.id
        LIMIT 1
        """,
    )
    if slot is None:
        sys.exit("no bookable schedule; run flask --app hospital init-db --seed first")

    patient = one(
        conn,
        """
        SELECT p.id, p.name FROM patients AS p
        WHERE NOT EXISTS (
            SELECT 1 FROM registrations AS r
            WHERE r.patient_id = p.id AND r.schedule_id = %s
        )
        ORDER BY p.id LIMIT 1
        """,
        (slot["id"],),
    )
    if patient is None:
        sys.exit("every patient already booked that schedule; reseed the demo data")

    session = Session()

    # The booking form, and therefore its CSRF token, only renders once a
    # schedule with free slots is selected.
    token = session.csrf_token("/?schedule={}".format(slot["id"]))
    status, _ = session.post(
        "/registrations",
        {"csrf_token": token, "patient_id": patient["id"], "schedule": slot["id"]},
    )
    if status != 303:
        sys.exit("booking failed with HTTP {}".format(status))
    registration = one(conn, "SELECT MAX(id) AS id FROM registrations")
    registration_id = registration["id"]
    print(
        "booking OK: registration={} schedule={} {} {} {} ({})".format(
            registration_id,
            slot["id"],
            slot["department_name"],
            slot["doctor_name"],
            slot["visit_date"],
            patient["name"],
        )
    )

    status, body = session.get("/registrations/{}/record".format(registration_id))
    if status != 200 or not FORM_PATTERN.search(body):
        sys.exit("record page for a new registration should show the entry form")
    print("record form OK: registration={} shows the entry form".format(registration_id))

    record_form = {
        "csrf_token": session.csrf_token("/registrations/{}/record".format(registration_id)),
        "diagnosis": "急性支气管炎",
        "prescription": "阿莫西林胶囊 0.5g，每日三次，口服，共 5 天",
    }
    status, _ = session.post(
        "/registrations/{}/record".format(registration_id), record_form
    )
    if status != 303:
        sys.exit("saving the record failed with HTTP {}".format(status))

    status, body = session.get("/registrations/{}/record".format(registration_id))
    if status != 200 or "急性支气管炎" not in body or FORM_PATTERN.search(body):
        sys.exit("saved record is not shown on the record page")

    saved = one(
        conn,
        """
        SELECT m.id, r.status FROM medical_records AS m
        JOIN registrations AS r ON r.id = m.registration_id
        WHERE m.registration_id = %s
        """,
        (registration_id,),
    )
    print(
        "record OK: record={} registration={} status={}".format(
            saved["id"], registration_id, saved["status"]
        )
    )

    status, body = session.post(
        "/registrations/{}/record".format(registration_id), record_form
    )
    if status != 409 or "已录入过病历" not in body:
        sys.exit("a second record should be refused with 409, got {}".format(status))
    print("duplicate rejected: 409")

    total = one(
        conn,
        "SELECT COUNT(*) AS total FROM medical_records WHERE registration_id = %s",
        (registration_id,),
    )["total"]
    if total != 1:
        sys.exit("one registration ended up with {} records".format(total))

    remaining = one(conn, "SELECT remaining_slots FROM schedules WHERE id = %s", (slot["id"],))
    expected = slot["remaining_slots"] - 1
    if remaining["remaining_slots"] != expected:
        sys.exit(
            "remaining slots {} should be {}".format(remaining["remaining_slots"], expected)
        )
    print(
        "remaining slots {} -> {} (writing the record changed nothing)".format(
            slot["remaining_slots"], remaining["remaining_slots"]
        )
    )

    conn.close()
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    main()
