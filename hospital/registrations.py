from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from . import db
from .auth import roles_required
from .forms import require_csrf


bp = Blueprint("registrations", __name__, url_prefix="/registrations")
STATUSES = {
    "booked": "已挂号",
    "checked_in": "候诊中",
    "completed": "已就诊",
    "cancelled": "已取消",
    "no_show": "未到诊",
    "missed": "过号",
}


@bp.get("")
@roles_required("registrar")
def directory():
    status = request.args.get("status")
    return render_template(
        "registrations.html", registrations=db.list_registrations(status if status in STATUSES else None),
        statuses=STATUSES, status=status,
    )


@bp.post("/<int(min=1,max=4294967295):registration_id>/cancel")
@roles_required("registrar")
def cancel(registration_id):
    require_csrf("退号表单已失效，请刷新页面后重试。")
    try:
        db.cancel_registration(
            registration_id,
            actor_id=g.account["id"],
            reason=request.form.get("reason", ""),
            channel="counter",
        )
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.RegistrationClosed:
        return render_template("error.html", message="该挂号已退号、已就诊或已有病历。"), 409
    except db.SlotLimitExceeded:
        return render_template("error.html", message="余号已达上限，请联系排班管理员。"), 409
    except db.InvalidTransition as error:
        return render_template("error.html", message=error.message), 409

    flash(f"挂号单 {registration_id} 已退号，已释放 1 个号源。")
    return redirect(url_for("registrations.directory"), code=303)


@bp.post("/<int(min=1,max=4294967295):registration_id>/check-in")
@roles_required("registrar", "patient")
def check_in(registration_id):
    require_csrf("签到表单已失效，请刷新页面后重试。")
    patient_id = g.account["patient_id"] if g.account["role"] == "patient" else None
    try:
        result = db.check_in(registration_id, g.account["id"], patient_id=patient_id)
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.CheckinWindowClosed as error:
        return render_template("error.html", message=str(error)), 409
    except db.InvalidTransition as error:
        return render_template("error.html", message=error.message), 409

    if result["already_checked_in"]:
        flash(f"该挂号已签到，候诊号 {result['queue_no']}。")
    else:
        flash(f"签到成功，候诊号 {result['queue_no']}。")
    if g.account["role"] == "patient":
        return redirect(url_for("portal.registrations"), code=303)
    return redirect(url_for("registrations.directory"), code=303)


@bp.post("/<int(min=1,max=4294967295):registration_id>/missed")
@roles_required("doctor")
def missed(registration_id):
    require_csrf("操作表单已失效，请刷新页面后重试。")
    try:
        db.mark_missed(registration_id, g.account["id"], doctor_id=g.account["doctor_id"])
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.InvalidTransition as error:
        return render_template("error.html", message=error.message), 409
    flash(f"挂号单 {registration_id} 已标记过号，患者可复签。")
    return redirect(url_for("records.list_records"), code=303)


@bp.post("/<int(min=1,max=4294967295):registration_id>/recheck")
@roles_required("doctor")
def recheck(registration_id):
    require_csrf("操作表单已失效，请刷新页面后重试。")
    try:
        result = db.recheck(registration_id, g.account["id"], doctor_id=g.account["doctor_id"])
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.CheckinWindowClosed as error:
        return render_template("error.html", message=str(error)), 409
    except db.InvalidTransition as error:
        return render_template("error.html", message=error.message), 409
    flash(f"复签成功，新的候诊号 {result['queue_no']}。")
    return redirect(url_for("records.list_records"), code=303)
