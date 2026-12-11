"""A3 / A4 / A6 / A8 并发与幂等证据脚本（Z6）。

用法：
    .\\.venv\\Scripts\\python.exe scripts\\evidence_booking_concurrency.py

需要：可用的 MySQL（默认 hospital_registration 库）、已初始化的演示数据。
输出：控制台摘要 + docs/tests/evidence/<日期>/booking-concurrency.json
"""
import json
import os
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from hospital import create_app, db  # noqa: E402

app = create_app()
BARRIER = threading.Barrier(2)


def new_patient(index):
    """每次运行都新建患者，保证脚本可重复执行，不受历史挂号影响。"""
    identity = "DEMOEV" + uuid.uuid4().hex[:10].upper()
    connection = db.get_db()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
            ("并发证据患者%d" % index, identity),
        )
        connection.commit()
        return cursor.lastrowid


def ensure_schedule(doctor_id, offset, slot, slots):
    visit = date.today() + timedelta(days=offset)
    existing = db.fetch_one(
        "SELECT id FROM schedules WHERE doctor_id=%s AND visit_date=%s AND time_slot=%s",
        (doctor_id, visit, slot),
    )
    if existing:
        return existing["id"], visit
    return db.create_schedule(doctor_id, visit, slots, slot), visit


def with_slots(schedule_id, slots):
    """把排班余号设成固定值，保证脚本可重复执行。"""
    connection = db.get_db()
    with connection.cursor() as cursor:
        cursor.execute("UPDATE schedules SET remaining_slots = %s WHERE id = %s", (slots, schedule_id))
        connection.commit()


def in_thread(func, *args):
    with app.app_context():
        return func(*args)


def race(func_a, func_b):
    """两个线程在同一个 barrier 上同时起跑。"""
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(in_thread, func_a)
        second = pool.submit(in_thread, func_b)
        return first.result(), second.result()


def main():
    results = {"generated_at": datetime.now().isoformat(timespec="seconds"), "cases": {}}

    with app.app_context():
        doctor = db.fetch_one(
            "SELECT d.id FROM doctors d JOIN staff st ON st.id = d.staff_id "
            "WHERE st.status = 'active' AND d.can_schedule ORDER BY d.id LIMIT 1"
        )
        doctor_id = doctor["id"]
        p1, p2, p3 = (new_patient(i) for i in (1, 2, 3))

    # ---------------- A3：并发抢最后一号 ----------------
    with app.app_context():
        schedule_id, _ = ensure_schedule(doctor_id, 6, "PM", 1)
        db.adjust_schedule_slots(schedule_id, 0)
        with db.get_db().cursor() as cursor:
            cursor.execute("UPDATE schedules SET remaining_slots = 1 WHERE id = %s", (schedule_id,))
            db.get_db().commit()

        before_booked = db.fetch_one(
            "SELECT COUNT(*) c FROM registrations WHERE schedule_id=%s AND status='booked'", (schedule_id,)
        )["c"]

    def book_a():
        BARRIER.wait(timeout=10)
        try:
            return {"ok": True, "id": db.create_registration(p1, schedule_id)}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    def book_b():
        BARRIER.wait(timeout=10)
        try:
            return {"ok": True, "id": db.create_registration(p2, schedule_id)}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    a, b = race(book_a, book_b)
    with app.app_context():
        slots = db.fetch_one("SELECT remaining_slots FROM schedules WHERE id=%s", (schedule_id,))["remaining_slots"]
        booked_now = db.fetch_one(
            "SELECT COUNT(*) c FROM registrations WHERE schedule_id=%s AND status='booked'", (schedule_id,)
        )["c"]
        booked = booked_now - before_booked  # 只统计本次运行新增的有效挂号
    results["cases"]["A3"] = {
        "title": "并发抢最后一个号",
        "attempts": [a, b],
        "success_count": sum(1 for r in (a, b) if r["ok"]),
        "remaining_slots": slots,
        "active_registrations": booked,
        "passed": sum(1 for r in (a, b) if r["ok"]) == 1 and slots == 0 and booked == 1,
    }

    # ---------------- A4：并发退号只返一次 ----------------
    with app.app_context():
        schedule_id2, _ = ensure_schedule(doctor_id, 7, "AM", 5)
        with_slots(schedule_id2, 5)
        registration_id = db.create_registration(p3, schedule_id2)
        before = db.fetch_one("SELECT remaining_slots FROM schedules WHERE id=%s", (schedule_id2,))["remaining_slots"]

    def cancel_a():
        BARRIER.wait(timeout=10)
        try:
            db.cancel_registration(registration_id, reason="counter")
            return {"ok": True}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    def cancel_b():
        BARRIER.wait(timeout=10)
        try:
            db.cancel_registration(registration_id, reason="counter")
            return {"ok": True}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    ca, cb = race(cancel_a, cancel_b)
    with app.app_context():
        after = db.fetch_one("SELECT remaining_slots FROM schedules WHERE id=%s", (schedule_id2,))["remaining_slots"]
        status = db.fetch_one("SELECT status FROM registrations WHERE id=%s", (registration_id,))["status"]
    results["cases"]["A4"] = {
        "title": "并发退号只返还一次号源",
        "attempts": [ca, cb],
        "success_count": sum(1 for r in (ca, cb) if r["ok"]),
        "slots_before": before,
        "slots_after": after,
        "status": status,
        "passed": sum(1 for r in (ca, cb) if r["ok"]) == 1 and after == before + 1 and status == "cancelled",
    }

    # ---------------- A6：并发签到唯一候诊号 ----------------
    with app.app_context():
        schedule_id3, visit3 = ensure_schedule(doctor_id, 8, "AM", 3)
        with_slots(schedule_id3, 3)
        reg = db.create_registration(new_patient(4), schedule_id3)
        window = datetime.combine(visit3, time(7, 30))

    def check_a():
        BARRIER.wait(timeout=10)
        try:
            return {"ok": True, **db.check_in(reg, now=window)}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    def check_b():
        BARRIER.wait(timeout=10)
        try:
            return {"ok": True, **db.check_in(reg, now=window)}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": type(error).__name__}

    ia, ib = race(check_a, check_b)
    queues = {r.get("queue_no") for r in (ia, ib) if r["ok"]}
    with app.app_context():
        row = db.fetch_one("SELECT status, queue_no FROM registrations WHERE id=%s", (reg,))
        same_slot_count = db.fetch_one(
            "SELECT COUNT(*) c FROM registrations WHERE schedule_id=%s AND queue_no=%s",
            (schedule_id3, row["queue_no"]),
        )["c"]
    results["cases"]["A6"] = {
        "title": "并发签到只发一个候诊号",
        "attempts": [ia, ib],
        "queue_numbers": sorted(q for q in queues if q is not None),
        "final": row,
        "rows_with_queue_no": same_slot_count,
        "passed": len(queues) == 1 and row["status"] == "checked_in" and same_slot_count == 1,
    }

    # ---------------- A8：重复结算幂等 ----------------
    with app.app_context():
        future = datetime.now() + timedelta(days=30)
        first = db.settle_no_show(future)
        second = db.settle_no_show(future)
    results["cases"]["A8"] = {
        "title": "未到诊结算幂等",
        "first_run_settled": first,
        "second_run_settled": second,
        "passed": second == 0,
    }

    results["passed"] = all(case["passed"] for case in results["cases"].values())

    out_dir = REPO / "docs" / "tests" / "evidence" / date.today().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "booking-concurrency.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    for code, case in results["cases"].items():
        print(f"{code} {case['title']}: {'通过' if case['passed'] else '未通过'}")
    print("总体:", "全部通过" if results["passed"] else "存在未通过项")
    print("证据文件:", out_path)
    return 0 if results["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
