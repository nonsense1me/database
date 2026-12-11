"""Z3 退号规则证据：线上/窗口、必填原因、停诊不计次、退号重挂。

输出：docs/tests/evidence/<日期>/cancel-rules.json
"""
import json
import os
import sys
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from hospital import create_app, db  # noqa: E402

app = create_app()


def _admin_id():
    with app.app_context():
        row = db.fetch_one("SELECT id FROM sys_accounts WHERE role = 'admin' ORDER BY id LIMIT 1")
        return (row or {}).get("id", 0)


ADMIN_ID = _admin_id()


def new_patient():
    identity = "DEMOZ3" + uuid.uuid4().hex[:10].upper()
    connection = db.get_db()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
            ("退号证据患者", identity),
        )
        connection.commit()
        return cursor.lastrowid


def schedule_for(doctor_id, offset, slot, slots):
    visit = date.today() + timedelta(days=offset)
    row = db.fetch_one(
        "SELECT id FROM schedules WHERE doctor_id=%s AND visit_date=%s AND time_slot=%s",
        (doctor_id, visit, slot),
    )
    if row:
        connection = db.get_db()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE schedules SET remaining_slots=%s WHERE id=%s", (slots, row["id"]))
            connection.commit()
        return row["id"], visit
    return db.create_schedule(doctor_id, visit, slots, slot), visit


def free_schedule(doctor_id, slot, slots):
    """在放号窗口内找一个可用排班：优先复用开放且无接诊中的，其次新建。"""
    candidate_slots = (slot, "PM" if slot == "AM" else "AM")
    for candidate in candidate_slots:
        for offset in range(1, db.BOOK_AHEAD_DAYS + 1):
            visit = date.today() + timedelta(days=offset)
            row = db.fetch_one(
                "SELECT id, status FROM schedules WHERE doctor_id=%s AND visit_date=%s AND time_slot=%s",
                (doctor_id, visit, candidate),
            )
            if row is None:
                return db.create_schedule(doctor_id, visit, slots, candidate), visit
            busy = db.fetch_one(
                "SELECT 1 FROM registrations WHERE schedule_id=%s AND status IN ('checked_in','missed') LIMIT 1",
                (row["id"],),
            )
            if busy:
                continue
            if row["status"] != "open":
                # 证据脚本自己造的停诊排班可以重新开放，保证脚本可重复执行
                connection = db.get_db()
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE schedules SET status='open', suspend_reason=NULL WHERE id=%s",
                        (row["id"],),
                    )
                    connection.commit()
            connection = db.get_db()
            with connection.cursor() as cursor:
                cursor.execute("UPDATE schedules SET remaining_slots=%s WHERE id=%s", (slots, row["id"]))
                connection.commit()
            return row["id"], visit
    raise RuntimeError("未来 %d 天内没有可用排班" % db.BOOK_AHEAD_DAYS)


def insert_registration(patient_id, schedule_id):
    connection = db.get_db()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO registrations (patient_id, schedule_id, checkin_code) VALUES (%s, %s, %s)",
            (patient_id, schedule_id, uuid.uuid4().hex[:12].upper()),
        )
        connection.commit()
        return cursor.lastrowid


def capture(func):
    try:
        return {"ok": True, "result": func()}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "code": getattr(error, "code", type(error).__name__)}


def main():
    cases = {}
    with app.app_context():
        doctor = db.fetch_one(
            "SELECT d.id FROM doctors d JOIN staff st ON st.id = d.staff_id "
            "WHERE st.status='active' AND d.can_schedule ORDER BY d.id LIMIT 1"
        )
        did = doctor["id"]

        s1, _ = free_schedule(did, "AM", 6)
        p1 = new_patient()
        reg1 = db.create_registration(p1, s1)
        cases["counter_without_reason"] = capture(lambda: db.cancel_registration(reg1, channel="counter"))
        cases["counter_with_reason"] = capture(
            lambda: db.cancel_registration(reg1, channel="counter", reason="患者临时有事")
        )

        s2, v2 = schedule_for(did, 0, "PM", 6)
        p2 = new_patient()
        reg2 = insert_registration(p2, s2)
        cases["same_day_online"] = capture(
            lambda: db.cancel_registration(
                reg2, channel="online", patient_id=p2, now=datetime.combine(v2, time(9, 0))
            )
        )
        cases["same_day_counter"] = capture(
            lambda: db.cancel_registration(reg2, channel="counter", reason="当日号窗口代退")
        )

        s3, v3 = free_schedule(did, "AM", 6)
        p3 = new_patient()
        reg3 = db.create_registration(p3, s3)
        cases["online_within_two_hours"] = capture(
            lambda: db.cancel_registration(
                reg3, channel="online", patient_id=p3, now=datetime.combine(v3, time(7, 30))
            )
        )
        cases["online_before_deadline"] = capture(
            lambda: db.cancel_registration(
                reg3, channel="online", patient_id=p3, now=datetime.combine(v3, time(5, 0))
            )
        )

        p4 = new_patient()
        suspended_ids = []
        for _ in range(3):
            sid, _ = free_schedule(did, "AM", 2)
            db.create_registration(p4, sid)
            db.suspend_schedule(sid, ADMIN_ID, reason="停诊不计次验证")
            suspended_ids.append(sid)
        connection = db.get_db()
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE schedules SET status='open', suspend_reason=NULL WHERE id IN (%s)"
                % ",".join(["%s"] * len(suspended_ids)),
                tuple(suspended_ids),
            )
            connection.commit()
        s9, _ = free_schedule(did, "PM", 2)
        cases["suspended_not_counted"] = capture(lambda: db.create_registration(p4, s9))

        p5 = new_patient()
        s10, _ = free_schedule(did, "AM", 3)
        reg5 = db.create_registration(p5, s10)
        db.cancel_registration(reg5, channel="counter", reason="改期")
        cases["rebook_after_cancel"] = capture(lambda: db.create_registration(p5, s10))

    expectations = {
        "counter_without_reason": {"ok": False, "code": "REASON_REQUIRED"},
        "counter_with_reason": {"ok": True},
        "same_day_online": {"ok": False, "code": "SAME_DAY_ONLINE"},
        "same_day_counter": {"ok": True},
        "online_within_two_hours": {"ok": False, "code": "REFUND_DEADLINE_PASSED"},
        "online_before_deadline": {"ok": False, "code": "SAME_DAY_ONLINE"},
        "suspended_not_counted": {"ok": True},
        "rebook_after_cancel": {"ok": True},
    }
    for name, expected in expectations.items():
        actual = cases[name]
        cases[name]["expected"] = expected
        cases[name]["passed"] = actual["ok"] == expected["ok"] and (
            expected.get("code") is None or actual.get("code") == expected["code"]
        )

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "cases": cases,
        "passed": all(case["passed"] for case in cases.values()),
    }
    out_dir = REPO / "docs" / "tests" / "evidence" / date.today().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "cancel-rules.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for name, case in cases.items():
        print(f"{name}: {'通过' if case['passed'] else '未通过'}")
    print("总体:", "全部通过" if payload["passed"] else "存在未通过项")
    print("证据文件:", out_path)
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
