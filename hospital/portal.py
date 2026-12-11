"""Patient-only views scoped to the account's attached patient record."""

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from . import db
from .auth import roles_required
from .forms import require_csrf
from .registrations import STATUSES


bp = Blueprint("portal", __name__, url_prefix="/patient")
bp.before_request(roles_required("patient")(lambda: None))


@bp.get("/registrations")
def registrations():
    status = request.args.get("status")
    status = status if status in STATUSES else None
    patient_id = g.account["patient_id"]
    notices = db.fetch_all("""
        SELECT n.registration_id, r.cancelled_visit_date, r.cancelled_time_slot, r.cancel_reason
        FROM patient_notifications AS n JOIN registrations AS r ON r.id = n.registration_id
        WHERE n.patient_id = %s AND r.patient_id = %s AND n.event_type = 'schedule.suspended'
        ORDER BY n.id DESC
    """, (patient_id, patient_id))
    return render_template(
        "registrations.html",
        registrations=db.list_registrations(status, patient_id=patient_id),
        statuses=STATUSES, status=status, patient_view=True, suspension_notices=notices,
    )


@bp.get("/registrations/<int(min=1,max=4294967295):registration_id>/record")
def record(registration_id):
    registration = db.get_registration(registration_id, patient_id=g.account["patient_id"])
    if registration is not None and registration["status"] == "completed":
        # Drafts are private to the doctor; patients only ever see confirmed text.
        medical_record = db.get_medical_record(registration_id, confirmed_only=True)
        if medical_record is not None:
            return render_template("patient_record.html", registration=registration, record=medical_record)
    return render_template("error.html", message="未找到可查看的病历。"), 404


@bp.post("/registrations/<int(min=1,max=4294967295):registration_id>/cancel")
def cancel(registration_id):
    require_csrf("退号表单已失效，请刷新页面后重试。")
    try:
        db.cancel_registration(
            registration_id,
            actor_id=g.account["id"],
            channel="online",
            patient_id=g.account["patient_id"],
        )
    except db.RegistrationNotFound:
        return render_template("error.html", message="挂号单不存在。"), 404
    except db.InvalidTransition as error:
        return render_template("error.html", message=error.message), 409
    except db.RegistrationClosed:
        return render_template("error.html", message="该挂号已退号、已就诊或已有病历。"), 409
    except db.SlotLimitExceeded:
        return render_template("error.html", message="余号已达上限，请联系排班管理员。"), 409

    flash(f"挂号单 {registration_id} 已退号，号源已释放。")
    return redirect(url_for("portal.registrations"), code=303)
