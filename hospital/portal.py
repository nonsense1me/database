"""Patient-only views scoped to the account's attached patient record."""

from flask import Blueprint, g, render_template, request

from . import db
from .auth import roles_required
from .registrations import STATUSES


bp = Blueprint("portal", __name__, url_prefix="/patient")
bp.before_request(roles_required("patient")(lambda: None))


@bp.get("/registrations")
def registrations():
    status = request.args.get("status")
    status = status if status in STATUSES else None
    return render_template(
        "registrations.html",
        registrations=db.list_registrations(status, patient_id=g.account["patient_id"]),
        statuses=STATUSES, status=status, patient_view=True,
    )


@bp.get("/registrations/<int(min=1,max=4294967295):registration_id>/record")
def record(registration_id):
    registration = db.get_registration(registration_id, patient_id=g.account["patient_id"])
    if registration is not None and registration["status"] == "completed":
        medical_record = db.get_medical_record(registration_id, confirmed_only=True)
        if medical_record is not None:
            return render_template("patient_record.html", registration=registration, record=medical_record)
    return render_template("error.html", message="未找到可查看的病历。"), 404
