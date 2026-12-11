from datetime import date, datetime, time, timedelta

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .auth import roles_required
from .forms import csrf_token, read_fee, read_id, require_csrf


bp = Blueprint("schedules", __name__, url_prefix="/schedules")
bp.before_request(roles_required("admin")(lambda: None))
TIME_SLOTS = {"AM": "上午", "PM": "下午", "FULL": "全天"}
NEW_TIME_SLOTS = {"AM", "PM"}
BOOKING_STATUS_LABELS = {
    "available": "可预约",
    "waiting": "待放号",
    "deadline": "已停挂",
    "sold_out": "已约满",
    "past": "已过期",
    "suspended": "已停诊",
    "closed": "已关闭",
    "unavailable": "医生或科室不可预约",
}
SCHEDULE_PATH = "/<int(min=1,max=4294967295):schedule_id>"
EXPIRED_FORM = "排班表单已失效，请刷新页面后重试。"
INVALID_DETAILS = "请选择医生、有效的出诊日期和时段。"
SCHEDULE_NOT_FOUND = "该排班不存在，请返回列表重新选择。"


def parse_visit_date(value):
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    if parsed.year >= 1000 and parsed.isoformat() == value:
        return parsed
    return None


def schedule_draft(schedule):
    draft = dict(schedule or {})
    for field in ("start_time", "end_time"):
        value = draft.get(field)
        if value is not None:
            hours, remainder = divmod(int(value.total_seconds()), 3600)
            minutes, seconds = divmod(remainder, 60)
            draft[field] = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    for field in ("release_time", "booking_deadline"):
        if draft.get(field) is not None:
            draft[field] = draft[field].isoformat(timespec="seconds")
    return draft


def schedule_form_values(schedule=None):
    draft = schedule_draft(schedule)
    draft["doctor_id"] = read_id(request.form, "doctor_id") if "doctor_id" in request.form else draft.get("doctor_id")
    draft["time_slot"] = request.form.get("time_slot", draft.get("time_slot", "AM"))
    if "visit_date" in request.form:
        draft["visit_date"] = parse_visit_date(request.form["visit_date"].strip())
    details = {}
    for field in db.SCHEDULE_DETAIL_FIELDS:
        if field not in request.form:
            continue
        value = request.form[field].strip()
        draft[field] = value
        try:
            if not value:
                details[field] = None
            elif field == "room":
                if len(value) > 80:
                    raise ValueError
                details[field] = value
            elif field == "registration_fee":
                details[field] = read_fee(request.form)
                if details[field] is None:
                    raise ValueError
            elif field in ("start_time", "end_time"):
                parsed = time.fromisoformat(value)
                if parsed.tzinfo or parsed.microsecond:
                    raise ValueError
                details[field] = timedelta(hours=parsed.hour, minutes=parsed.minute, seconds=parsed.second)
            else:
                parsed = datetime.fromisoformat(value)
                if parsed.tzinfo or parsed.year < 1000 or parsed.microsecond:
                    raise ValueError
                details[field] = parsed
        except ValueError:
            return draft, details, "请检查诊室、费用或时间的格式。"

    merged = {**(schedule or {}), **details}
    start, end = merged.get("start_time"), merged.get("end_time")
    if (start is not None or end is not None) and (start is None or end is None or start >= end):
        return draft, details, "请同时填写开始和结束时间，结束须晚于开始。"
    release, deadline = merged.get("release_time"), merged.get("booking_deadline")
    if release is not None and deadline is not None and release >= deadline:
        return draft, details, "停挂时间须晚于放号时间。"
    return draft, details, None


def constraint_error(error):
    if error.errno == errorcode.ER_DUP_ENTRY:
        return "该医生在这一天的所选时段已有排班。", 409
    if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
        return "所选医生不存在，请重新选择。", 400
    raise error


def render_directory(*, doctor_id=None, visit_date=None, draft=None, error=None):
    if draft is None:
        draft = {"doctor_id": doctor_id, "visit_date": visit_date, "remaining_slots": 0, "time_slot": "AM"}
    return render_template(
        "schedules/list.html",
        schedules=db.list_schedules(None, doctor_id, visit_date=visit_date, include_past=True),
        doctors=db.list_schedule_doctors(),
        filter_doctors=db.list_schedule_doctors(include_inactive=True),
        filter_doctor=doctor_id,
        filter_date=visit_date,
        booking_status_labels=BOOKING_STATUS_LABELS,
        draft=draft,
        error=error,
        max_slots=db.MAX_REMAINING_SLOTS,
        csrf_token=csrf_token(),
    )


def render_edit(schedule, *, draft=None, error=None):
    return render_template(
        "schedules/edit.html",
        schedule=schedule,
        booking_status_labels=BOOKING_STATUS_LABELS,
        doctors=db.list_schedule_doctors(),
        draft=schedule_draft(schedule) if draft is None else draft,
        error=error,
        max_slots=db.MAX_REMAINING_SLOTS,
        csrf_token=csrf_token(),
    )


@bp.get("")
def directory():
    doctor_id = read_id(request.args, "doctor")
    date_filter = request.args.get("date", "").strip()
    visit_date = parse_visit_date(date_filter)
    if date_filter and visit_date is None:
        return render_directory(doctor_id=doctor_id, error="请填写有效的筛选日期。"), 400
    return render_directory(doctor_id=doctor_id, visit_date=visit_date)


@bp.post("")
def create():
    require_csrf(EXPIRED_FORM)
    draft, details, error = schedule_form_values()
    capacity_field = "initial_slots" if "initial_slots" in request.form else "remaining_slots"
    remaining_slots = request.form.get(capacity_field, type=int)
    draft["remaining_slots"] = request.form.get(capacity_field, "")
    if error:
        return render_directory(draft=draft, error=error), 400
    if draft["doctor_id"] is None or draft.get("visit_date") is None or draft["time_slot"] not in NEW_TIME_SLOTS:
        return render_directory(draft=draft, error=INVALID_DETAILS), 400
    if remaining_slots is None or not 0 <= remaining_slots <= db.MAX_REMAINING_SLOTS:
        return render_directory(draft=draft, error="初始余号必须是在允许范围内的非负整数。"), 400

    try:
        schedule_id = db.create_schedule(draft["doctor_id"], draft["visit_date"], remaining_slots,
                                         draft["time_slot"], details=details)
    except db.ScheduleOverlap:
        return render_directory(draft=draft, error="该医生在这一天的所选时段已有排班（含历史全天排班）。"), 409
    except db.ScheduleUnavailable:
        return render_directory(draft=draft, error="所选医生当前不可排班，请重新选择。"), 400
    except IntegrityError as error:
        message, status = constraint_error(error)
        return render_directory(draft=draft, error=message), status

    flash(f"排班已新增，编号 {schedule_id}。")
    return redirect(
        url_for("schedules.directory", doctor=draft["doctor_id"], date=draft["visit_date"].isoformat()),
        code=303,
    )


@bp.route(SCHEDULE_PATH + "/edit", methods=["GET", "POST"])
def edit(schedule_id):
    if request.method == "POST":
        require_csrf(EXPIRED_FORM)
    schedule = db.get_schedule(schedule_id)
    if schedule is None:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404
    if request.method != "POST":
        return render_edit(schedule)

    draft, details, error = schedule_form_values(schedule)
    if error:
        return render_edit(schedule, draft=draft, error=error), 400
    if (draft["doctor_id"] is None or draft["visit_date"] is None or draft["time_slot"] not in TIME_SLOTS
            or (draft["time_slot"] == "FULL" and schedule["time_slot"] != "FULL")):
        return render_edit(schedule, draft=draft, error=INVALID_DETAILS), 400
    try:
        updated = db.update_schedule(schedule_id, draft["doctor_id"], draft["visit_date"], draft["time_slot"], details=details)
    except db.ScheduleLocked:
        return render_edit(db.get_schedule(schedule_id), error="该排班已有挂号，医生、日期、时段、出诊时间和费用不可更改。"), 409
    except db.ScheduleOverlap:
        return render_edit(schedule, draft=draft, error="该医生在这一天的所选时段已有排班（含历史全天排班）。"), 409
    except db.ScheduleUnavailable:
        return render_edit(schedule, draft=draft, error="所选医生当前不可排班，请重新选择。"), 400
    except IntegrityError as error:
        message, status = constraint_error(error)
        return render_edit(schedule, draft=draft, error=message), status
    if not updated and db.get_schedule(schedule_id) is None:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404

    flash("排班信息已保存。")
    return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)


@bp.post(SCHEDULE_PATH + "/slots")
def adjust_slots(schedule_id):
    require_csrf(EXPIRED_FORM)
    if "total_slots" in request.form:
        schedule = db.get_schedule(schedule_id)
        if schedule is None:
            return render_directory(error=SCHEDULE_NOT_FOUND), 404
        total = request.form.get("total_slots", type=int)
        if total is None or not 0 <= total <= db.MAX_REMAINING_SLOTS:
            return render_edit(schedule, error="请填写有效的总容量。"), 400
        try:
            db.set_schedule_capacity(schedule_id, total)
        except db.SlotLimitExceeded:
            return render_edit(db.get_schedule(schedule_id), error="总容量不得低于未释放的挂号数。"), 409
        flash("排班总容量已更新。")
        return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)
    delta = request.form.get("slot_delta", type=int)
    if delta is not None and 0 < abs(delta) <= db.MAX_REMAINING_SLOTS:
        if db.adjust_schedule_slots(schedule_id, delta):
            flash(f"余号已调整 {delta:+d}。")
            return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)
        error, status = "调整后的余号超出可用范围，请核对当前余号和待诊挂号。", 409
    else:
        error, status = "请输入允许范围内的非零整数。", 400

    schedule = db.get_schedule(schedule_id)
    if schedule is None:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404
    return render_edit(schedule, error=error), status


@bp.post(SCHEDULE_PATH + "/suspend")
def suspend(schedule_id):
    require_csrf(EXPIRED_FORM)
    schedule = db.get_schedule(schedule_id)
    if schedule is None:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404
    reason = request.form.get("reason", "").strip()
    if not 1 <= len(reason) <= 200:
        return render_edit(schedule, error="请填写停诊原因，最多 200 字。"), 400
    try:
        cancelled = db.suspend_schedule(schedule_id, g.account["id"], reason)
    except db.ScheduleHasConsultation:
        return render_edit(schedule, error="该时段仍有接诊中的患者，请先完成接诊或退回候诊。"), 409
    flash(f"排班已停诊，共取消 {cancelled} 笔挂号，号源保持不变。")
    return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)
