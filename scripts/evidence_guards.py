"""A5（排班硬锁与停诊不返号）与 A9（越权拦截）证据。

输出：docs/tests/evidence/<日期>/guards.json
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
    identity = "DEMOGD" + uuid.uuid4().hex[:10].upper()
    connection = db.get_db()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
            ("越权证据患者", identity),
        )
        connection.commit()
        return cursor.lastrowid


def free_schedule(doctor_id, slot, slots, exclude=()):
    for offset in range(1, db.BOOK_AHEAD_DAYS + 1):
        visit = date.today() + timedelta(days=offset)
        row = db.fetch_one(
            "SELECT id, status FROM schedules WHERE doctor_id=%s AND visit_date=%s AND time_slot=%s",
            (doctor_id, visit, slot),
        )
        if row is None:
            return db.create_schedule(doctor_id, visit, slots, slot), visit
        if row["id"] in exclude:
            continue
        busy = db.fetch_one(
            "SELECT 1 FROM registrations WHERE schedule_id=%s AND status IN ('checked_in','missed') LIMIT 1",
            (row["id"],),
        )
        if busy:
            continue
        connection = db.get_db()
        with connection.cursor() as cursor:
            if row["status"] != "open":
                # 证据脚本自己造的停诊排班可以重新开放，保证脚本可重复执行
                cursor.execute(
                    "UPDATE schedules SET status='open', suspend_reason=NULL WHERE id=%s",
                    (row["id"],),
                )
            cursor.execute("UPDATE schedules SET remaining_slots=%s WHERE id=%s", (slots, row["id"]))
            connection.commit()
        return row["id"], visit
    raise RuntimeError("没有可用排班")


def capture(func):
    try:
        return {"ok": True, "result": func()}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "code": getattr(error, "code", type(error).__name__)}


def main():
    cases = {}

    with app.app_context():
        doctors = db.fetch_all(
            "SELECT d.id FROM doctors d JOIN staff st ON st.id = d.staff_id "
            "WHERE st.status='active' AND d.can_schedule ORDER BY d.id LIMIT 2"
        )
        doctor_id = doctors[0]["id"]
        other_doctor_id = doctors[1]["id"] if len(doctors) > 1 else doctor_id

        # ---- A5：已有挂号的排班硬锁 ----
        schedule_id, _ = free_schedule(doctor_id, "AM", 5)
        patient_id = new_patient()
        registration_id = db.create_registration(patient_id, schedule_id)
        visit = db.fetch_one("SELECT visit_date FROM schedules WHERE id=%s", (schedule_id,))["visit_date"]
        cases["a5_schedule_locked"] = capture(
            lambda: db.update_schedule(schedule_id, doctor_id, visit + timedelta(days=1), "AM")
        )

        # ---- A5：停诊取消不返号 ----
        before = db.fetch_one("SELECT remaining_slots FROM schedules WHERE id=%s", (schedule_id,))["remaining_slots"]
        cancelled = db.suspend_schedule(schedule_id, ADMIN_ID, reason="证据：停诊不返号")
        after = db.fetch_one("SELECT remaining_slots FROM schedules WHERE id=%s", (schedule_id,))["remaining_slots"]
        cases["a5_suspend_no_refund"] = {
            "passed": cancelled >= 1 and before == after,
            "cancelled": cancelled,
            "slots_before": before,
            "slots_after": after,
        }

        # ---- A9：患者只能退自己的号 ----
        schedule2, _ = free_schedule(doctor_id, "PM", 3)
        owner = new_patient()
        stranger = new_patient()
        owner_reg = db.create_registration(owner, schedule2)
        cases["a9_cancel_other_patient"] = capture(
            lambda: db.cancel_registration(owner_reg, channel="online", patient_id=stranger)
        )

        # ---- A9：医生只能操作本人排班 ----
        cases["a9_doctor_other_schedule"] = capture(
            lambda: db.mark_missed(owner_reg, doctor_id=other_doctor_id)
        )

        # ---- A5：停诊后同学期排班不可预约 ----
        cases["a5_suspended_not_bookable"] = capture(
            lambda: db.create_registration(new_patient(), schedule_id)
        )

        # ---- A8：爽约冻结与管理员解封 ----
        from datetime import datetime as _dt, timedelta as _td

        frozen_patient = new_patient()
        used = set()
        for _ in range(db.NO_SHOW_LIMIT):
            sid, _visit = free_schedule(doctor_id, "AM", 2, exclude=used)
            used.add(sid)
            db.create_registration(frozen_patient, sid)
        db.settle_no_show(_dt.now() + _td(days=30))
        cases["a8_frozen_before_unfreeze"] = {
            "frozen": db.freeze_status(frozen_patient)["frozen"],
            "no_shows": db.freeze_status(frozen_patient)["no_shows"],
        }
        cases["a8_frozen_before_unfreeze"]["passed"] = (
            cases["a8_frozen_before_unfreeze"]["frozen"] is True
        )

        cases["a8_unfreeze"] = capture(
            lambda: db.unfreeze_patient(frozen_patient, reason="复核后确认误判，管理员解封")
        )
        cases["a8_unfreeze"]["passed"] = cases["a8_unfreeze"]["ok"] is True
        after_unfreeze = db.freeze_status(frozen_patient)
        cases["a8_frozen_after_unfreeze"] = {
            "frozen": after_unfreeze["frozen"],
            "passed": after_unfreeze["frozen"] is False,
        }

        # 恢复停诊，保证脚本可重复执行
        connection = db.get_db()
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE schedules SET status='open', suspend_reason=NULL WHERE id=%s",
                (schedule_id,),
            )
            connection.commit()

    expectations = {
        "a5_schedule_locked": {"ok": False, "code": "ScheduleLocked"},
        "a9_cancel_other_patient": {"ok": False, "code": "NOT_OWNER"},
        "a9_doctor_other_schedule": {"ok": False, "code": "NOT_OWNER"},
    }
    for name, expected in expectations.items():
        actual = cases[name]
        actual["expected"] = expected
        actual["passed"] = actual["ok"] == expected["ok"] and (
            expected.get("code") is None or actual.get("code") == expected["code"]
        )

    cases["a5_suspended_not_bookable"]["passed"] = cases["a5_suspended_not_bookable"]["ok"] is False

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "cases": cases,
        "passed": all(case["passed"] for case in cases.values()),
    }
    out_dir = REPO / "docs" / "tests" / "evidence" / date.today().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "guards.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for name, case in cases.items():
        print(f"{name}: {'通过' if case['passed'] else '未通过'}")
    print("总体:", "全部通过" if payload["passed"] else "存在未通过项")
    print("证据文件:", out_path)
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
