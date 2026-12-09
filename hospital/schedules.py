from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .forms import csrf_token, read_id, require_csrf


bp = Blueprint("schedules", __name__, url_prefix="/schedules")
SCHEDULE_PATH = "/<int(min=1,max=4294967295):schedule_id>"
EXPIRED_FORM = "排班表单已失效，请刷新页面后重试。"
INVALID_DETAILS = "请选择医生，并填写有效的出诊日期。"
SCHEDULE_NOT_FOUND = "该排班不存在，请返回列表重新选择。"
LOCKED_SCHEDULE = (
    "该排班已有挂号记录，不能更换医生或出诊日期；"
    "如需调整，请新建排班，或先处理相关挂号（余号仍可在此页调整）。"
)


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
        "visit_date": parse_visit_date(request.form.get("visit_date", "").strip()),
    }


def constraint_error(error):
    if error.errno == errorcode.ER_DUP_ENTRY:
        return "该医生在这一天已有排班。", 409
    if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
        return "所选医生不存在，请重新选择。", 400
    raise error


def render_directory(*, doctor_id=None, visit_date=None, draft=None, error=None):
    if draft is None:
        draft = {"doctor_id": doctor_id, "visit_date": visit_date, "remaining_slots": 0}
    return render_template(
        "schedules/list.html",
        schedules=db.list_schedules(None, doctor_id, visit_date=visit_date, include_past=True),
        doctors=db.list_schedule_doctors(),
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
    if draft["doctor_id"] is None or draft["visit_date"] is None:
        return render_directory(draft=draft, error=INVALID_DETAILS), 400
    if remaining_slots is None or not 0 <= remaining_slots <= db.MAX_REMAINING_SLOTS:
        return render_directory(draft=draft, error="初始余号必须是在允许范围内的非负整数。"), 400

    try:
        schedule_id = db.create_schedule(draft["doctor_id"], draft["visit_date"], remaining_slots)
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
    if draft["doctor_id"] is None or draft["visit_date"] is None:
        return render_edit(schedule, draft=draft, error=INVALID_DETAILS), 400

    changed = (
        draft["doctor_id"] != schedule["doctor_id"]
        or draft["visit_date"] != schedule["visit_date"]
    )
    if schedule["has_registrations"] and changed:
        return render_edit(schedule, draft=draft, error=LOCKED_SCHEDULE), 409
    if not changed:
        # 没有实际改动：既不用写库，也不该报错
        flash("排班信息已保存。")
        return redirect(url_for("schedules.edit", schedule_id=schedule_id), code=303)

    try:
        updated = db.update_schedule(schedule_id, draft["doctor_id"], draft["visit_date"])
    except IntegrityError as error:
        message, status = constraint_error(error)
        return render_edit(schedule, draft=draft, error=message), status
    if not updated:
        current = db.get_schedule(schedule_id)
        if current is None:
            return render_directory(error=SCHEDULE_NOT_FOUND), 404
        # 并发窗口：校验之后才出现的挂号，数据库层的条件也把这次修改拦住了
        return render_edit(current, draft=draft, error=LOCKED_SCHEDULE), 409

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
        error, status = "调整后的余号必须介于 0 和上限之间，请核对当前余号。", 409
    else:
        error, status = "请输入允许范围内的非零整数。", 400

    schedule = db.get_schedule(schedule_id)
    if schedule is None:
        return render_directory(error=SCHEDULE_NOT_FOUND), 404
    return render_edit(schedule, error=error), status
