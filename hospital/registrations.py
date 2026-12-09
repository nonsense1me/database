from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import db
from .auth import roles_required
from .forms import require_csrf


bp = Blueprint("registrations", __name__, url_prefix="/registrations")
bp.before_request(roles_required("registrar")(lambda: None))
STATUSES = {"booked": "已挂号", "completed": "已就诊", "cancelled": "已取消"}


@bp.get("")
def directory():
    status = request.args.get("status")
    return render_template(
        "registrations.html", registrations=db.list_registrations(status if status in STATUSES else None),
        statuses=STATUSES, status=status,
    )


@bp.post("/<int(min=1,max=4294967295):registration_id>/cancel")
def cancel(registration_id):
    require_csrf("退号表单已失效，请刷新页面后重试。")
    try:
        db.cancel_registration(registration_id)
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.RegistrationClosed:
        return render_template("error.html", message="该挂号已退号、已就诊或已有病历。"), 409
    except db.SlotLimitExceeded:
        return render_template("error.html", message="余号已达上限，请联系排班管理员。"), 409

    flash(f"挂号单 {registration_id} 已退号，已释放 1 个号源。")
    return redirect(url_for("registrations.directory"), code=303)
