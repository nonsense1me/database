"""Medical record module (owner: 小何).

A doctor writes a diagnosis and a prescription against one registration. Each
registration keeps at most one medical record: the unique key on
``medical_records.registration_id`` is the hard guarantee and this module turns
the duplicate into a readable 409 before the key is hit.
"""
import mysql.connector
from flask import (
    Blueprint,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from mysql.connector import errorcode

from . import db
from .auth import roles_required
from .forms import csrf_token, require_csrf

bp = Blueprint("records", __name__)
bp.before_request(roles_required("doctor")(lambda: None))

TEXT_MAX_LENGTH = 2000
MAX_ID = 4_294_967_295
MAX_QUERY_NAME_LENGTH = 60
CSRF_EXPIRED_MESSAGE = "表单已失效，请刷新页面后重试。"


def parse_record_form(form):
    """Return ``(values, errors)`` for the medical record form.

    Values are stripped first, so a field holding only spaces counts as empty.
    """
    values = {
        "diagnosis": (form.get("diagnosis") or "").strip(),
        "prescription": (form.get("prescription") or "").strip(),
    }
    errors = {}
    for field, label in (("diagnosis", "诊断结果"), ("prescription", "处方")):
        value = values[field]
        if not value:
            errors[field] = "请填写{}。".format(label)
        elif len(value) > TEXT_MAX_LENGTH:
            errors[field] = "{}不能超过 {} 字。".format(label, TEXT_MAX_LENGTH)
    return values, errors


@bp.errorhandler(403)
def invalid_form(error):
    """Keep the record page's own error layout for an expired form."""
    return render_record_error(error.description or CSRF_EXPIRED_MESSAGE, 403)


def read_id(values, name):
    value = values.get(name, type=int)
    if value is not None and 0 < value <= MAX_ID:
        return value
    return None


@bp.get("/records")
def list_records():
    registration_id = read_id(request.args, "registration")
    patient_name = (request.args.get("patient") or "").strip()[:MAX_QUERY_NAME_LENGTH]
    records = db.list_medical_records(registration_id, patient_name or None, doctor_id=g.account["doctor_id"])
    pending, pending_total = db.list_registrations_without_record(doctor_id=g.account["doctor_id"])
    return render_template(
        "records/list.html",
        records=records,
        pending=pending,
        pending_total=pending_total,
        registration_id=registration_id,
        patient_name=patient_name,
    )


@bp.route("/registrations/<int:registration_id>/record", methods=["GET", "POST"])
def record_for_registration(registration_id):
    if not 0 < registration_id <= MAX_ID:
        return render_record_error("挂号单号超出范围，请从病历管理页重新选择。", 404)

    if request.method == "POST":
        require_csrf(CSRF_EXPIRED_MESSAGE)

        values, errors = parse_record_form(request.form)
        registration = db.get_registration(registration_id, doctor_id=g.account["doctor_id"])
        if registration is None:
            return render_record_error("挂号单不存在，可能已被删除。", 404)
        if errors:
            return render_record_page(registration, values=values, errors=errors, status=400)

        try:
            record_id = db.create_medical_record(
                registration_id, values["diagnosis"], values["prescription"], doctor_id=g.account["doctor_id"]
            )
        except db.RegistrationNotFound:
            return render_record_error("挂号单不存在，可能已被删除。", 404)
        except (db.RegistrationClosed, db.ScheduleUnavailable):
            return render_record_error("挂号状态或医生接诊资格已变更，无法录入病历。", 409)
        except db.DuplicateMedicalRecord:
            return render_record_page(registration, error=duplicate_message(), status=409)
        except mysql.connector.IntegrityError as error:
            if error.errno == errorcode.ER_DUP_ENTRY:
                return render_record_page(registration, error=duplicate_message(), status=409)
            if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
                return render_record_error("挂号单不存在，可能已被删除。", 404)
            raise

        flash("病历录入成功，病历编号 {}。".format(record_id))
        return redirect(
            url_for("records.record_for_registration", registration_id=registration_id),
            code=303,
        )

    registration = db.get_registration(registration_id, doctor_id=g.account["doctor_id"])
    if registration is None:
        return render_record_error("挂号单不存在，可能已被删除。", 404)
    return render_record_page(registration)


def duplicate_message():
    return "该挂号单已录入过病历，一条挂号单只能有一份病历。"


def render_record_page(registration, *, values=None, errors=None, error=None, status=200):
    record = db.get_medical_record(registration["id"])
    return (
        render_template(
            "records/form.html",
            registration=registration,
            record=record,
            values=values or {"diagnosis": "", "prescription": ""},
            errors=errors or {},
            error=error,
            csrf_token=csrf_token(),
            max_length=TEXT_MAX_LENGTH,
        ),
        status,
    )


def render_record_error(message, status, *, back_to_detail=None):
    return (
        render_template(
            "records/error.html",
            message=message,
            status=status,
            back_to_detail=back_to_detail,
        ),
        status,
    )
