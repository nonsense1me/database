from datetime import date

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .auth import roles_required
from .forms import csrf_token, read_id, require_csrf


bp = Blueprint("schedules", __name__, url_prefix="/schedules")
bp.before_request(roles_required("admin")(lambda: None))
TIME_SLOTS = {"AM": "上午", "PM": "下午", "FULL": "全天"}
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


def schedule_form_values():
    return {
        "doctor_id": read_id(request.form, "doctor_id"),
        "time_slot": request.form.get("time_slot", "FULL"),
        "visit_date": parse_visit_date(request.form.get("visit_date", "").strip()),
    }


def constraint_error(error):
    if error.errno == errorcode.ER_DUP_ENTRY:
        return "该医生在这一天的所选时段已有排班。", 409
    if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
        return "所选医生不存在，请重新选择。", 400
    raise error


def render_directory(*, doctor_id=None, visit_date=None, draft=None, error=None):
    if draft is None:
        draft = {"doctor_id": doctor_id, "visit_date": visit_date, "remaining_slots": 0, "time_slot": "FULL"}
    return render_template(
        "schedules/list.html",
        schedules=db.list_schedules(None, doctor_id, visit_date=visit_date, include_past=True),
        doctors=db.list_schedule_doctors(),
        filter_doctors=db.list_schedule_doctors(include_inactive=True),
        filter_doctor=doctor_id,
        filter_date=visit_date,
        draft=draft,
        error=error,
        max_slots=db.MAX_REMAINING_SLOTS,
        csrf_token=csrf_token(),
    )


def render_edit(schedule, *, draft=None, error=None):
    return render_template(
        "schedules/edit.html",
        schedule=schedule,
        doctors=db.list_schedule_doctors(),
        draft=schedule if draft is None else draft,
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
    draft = schedule_form_values()
    remaining_slots = request.form.get("remaining_slots", type=int)
    draft["remaining_slots"] = request.form.get("remaining_slots", "")
    if draft["doctor_id"] is None or draft["visit_date"] is None or draft["time_slot"] not in TIME_SLOTS:
        return render_directory(draft=draft, error=INVALID_DETAILS), 400
    if remaining_slots is None or not 0 <= remaining_slots <= db.MAX_REMAINING_SLOTS:
        return render_directory(draft=draft, error="初始余号必须是在允许范围内的非负整数。"), 400

    try:
        schedule_id = db.create_schedule(draft["doctor_id"], draft["visit_date"], remaining_slots, draft["time_slot"])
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

    draft = schedule_form_values()
    if draft["doctor_id"] is None or draft["visit_date"] is None or draft["time_slot"] not in TIME_SLOTS:
        return render_edit(schedule, draft=draft, error=INVALID_DETAILS), 400
    try:
        updated = db.update_schedule(schedule_id, draft["doctor_id"], draft["visit_date"], draft["time_slot"])
    except db.ScheduleLocked:
        return render_edit(db.get_schedule(schedule_id), error="该排班已有有效挂号，只能调整余号。"), 409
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
@roles_required("admin")
def suspend(schedule_id):
    require_csrf("停诊表单已失效，请刷新页面后重试。")
    reason = request.form.get("reason", "").strip() or "停诊"
    if len(reason) > 200:
        reason = reason[:200]
    try:
        cancelled = db.suspend_schedule(schedule_id, g.account["id"], reason)
    except db.ScheduleUnavailable:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404
    except db.ScheduleHasConsultation:
        return render_edit(
            db.get_schedule(schedule_id),
            error="该时段有接诊中的记录，请先处理后再整场停诊。",
        ), 409
    flash(f"排班 {schedule_id} 已停诊，取消 {cancelled} 个预约（按规则不返号）。")
    return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)
