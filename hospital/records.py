"""Doctor workbench and electronic medical records (owner: 何欣忆 / Q1–Q5).

A registration keeps at most one medical record: the unique key on
``medical_records.registration_id`` is the hard guarantee. The workbench adds
the check-in queue, consultation hand-off, draft/confirm flow and immutable
revision snapshots expected by A6/A7 in the v2.0 rectification plan.
"""
import mysql.connector
from flask import (
    Blueprint,
    abort,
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


@bp.before_request
def require_workbench_role():
    """Doctors own the workbench; an admin may only open a record to revise it."""
    if g.account is None:
        return redirect(url_for("auth.login"), code=303)
    if g.account["role"] == "admin" and request.endpoint == "records.record_for_registration":
        return None
    if g.account["role"] != "doctor":
        abort(403, "当前账号无权访问此页面。")
    return None

TEXT_MAX_LENGTH = 2000
MAX_ID = 4_294_967_295
MAX_QUERY_NAME_LENGTH = 60
CSRF_EXPIRED_MESSAGE = "表单已失效，请刷新页面后重试。"
ACTION_DRAFT = "save_draft"
ACTION_CONFIRM = "confirm"
ACTION_REVISE = "revise"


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
    queue = db.list_doctor_queue(g.account["doctor_id"])
    return render_template(
        "records/list.html",
        records=records,
        pending=pending,
        pending_total=pending_total,
        queue=queue,
        registration_id=registration_id,
        patient_name=patient_name,
    )


def _queue_action_error(error):
    if isinstance(error, db.InvalidTransition):
        return render_record_error(error.message, 409)
    if isinstance(error, db.RegistrationNotFound):
        return render_record_error("挂号单不存在或不属于本人排班。", 404)
    if isinstance(error, (db.RegistrationClosed, db.ScheduleUnavailable, db.SigningNotAllowed)):
        return render_record_error("该挂号状态或接诊资格已变更，操作未被接受。", 409)
    raise error


@bp.post("/registrations/<int:registration_id>/start-consultation")
def start_consultation(registration_id):
    require_csrf(CSRF_EXPIRED_MESSAGE)
    try:
        db.start_consultation(
            registration_id,
            doctor_id=g.account["doctor_id"],
            account_id=g.account["id"],
        )
    except (db.InvalidTransition, db.RegistrationNotFound, db.RegistrationClosed,
            db.ScheduleUnavailable, db.SigningNotAllowed, db.CheckinWindowClosed) as error:
        return _queue_action_error(error)
    flash("已开始接诊，请填写或暂存病历。")
    return redirect(url_for("records.record_for_registration", registration_id=registration_id), code=303)


@bp.post("/registrations/<int:registration_id>/return-to-queue")
def return_to_queue(registration_id):
    require_csrf(CSRF_EXPIRED_MESSAGE)
    try:
        db.return_to_queue(
            registration_id,
            doctor_id=g.account["doctor_id"],
            account_id=g.account["id"],
        )
    except (db.InvalidTransition, db.RegistrationNotFound, db.RegistrationClosed,
            db.ScheduleUnavailable, db.SigningNotAllowed, db.CheckinWindowClosed) as error:
        return _queue_action_error(error)
    flash("已退回候诊，该患者仍在队列中。")
    return redirect(url_for("records.list_records"), code=303)


@bp.post("/registrations/<int:registration_id>/missed")
def mark_missed(registration_id):
    require_csrf(CSRF_EXPIRED_MESSAGE)
    try:
        db.mark_missed(registration_id, actor_id=g.account["id"], doctor_id=g.account["doctor_id"])
    except (db.InvalidTransition, db.RegistrationNotFound, db.RegistrationClosed,
            db.ScheduleUnavailable, db.SigningNotAllowed, db.CheckinWindowClosed) as error:
        return _queue_action_error(error)
    flash("已标记过号；患者复签后会排到队尾。")
    return redirect(url_for("records.list_records"), code=303)


@bp.post("/registrations/<int:registration_id>/recheck")
def recheck(registration_id):
    require_csrf(CSRF_EXPIRED_MESSAGE)
    try:
        db.recheck(registration_id, actor_id=g.account["id"], doctor_id=g.account["doctor_id"])
    except (db.InvalidTransition, db.RegistrationNotFound, db.RegistrationClosed,
            db.ScheduleUnavailable, db.SigningNotAllowed, db.CheckinWindowClosed) as error:
        return _queue_action_error(error)
    flash("患者已复签，排队序号已更新。")
    return redirect(url_for("records.list_records"), code=303)


@bp.route("/registrations/<int:registration_id>/record", methods=["GET", "POST"])
def record_for_registration(registration_id):
    if not 0 < registration_id <= MAX_ID:
        return render_record_error("挂号单号超出范围，请从病历管理页重新选择。", 404)

    registration = db.get_registration(registration_id, doctor_id=g.account["doctor_id"])
    if registration is None:
        return render_record_error("挂号单不存在或不属于本人排班。", 404)

    if request.method == "POST":
        require_csrf(CSRF_EXPIRED_MESSAGE)
        action = (request.form.get("action") or ACTION_CONFIRM).strip()
        values, errors = parse_record_form(request.form)

        if g.account["role"] == "admin":
            if action != ACTION_REVISE:
                return render_record_error("管理员只能修订已确认病历，不能录入或确认。", 403)
            reason = (request.form.get("reason") or "").strip()
            if errors:
                return render_record_page(registration, values=values, errors=errors, status=400, revise_mode=True)
            if not reason:
                return render_record_page(registration, values=values, error="请填写修订原因。", status=400, revise_mode=True)
            return _do_revision(registration, values, reason, is_admin=True)

        if action == ACTION_REVISE:
            reason = (request.form.get("reason") or "").strip()
            if errors:
                return render_record_page(registration, values=values, errors=errors, status=400, revise_mode=True)
            if not reason:
                return render_record_page(registration, values=values, error="请填写修订原因。", status=400, revise_mode=True)
            return _do_revision(registration, values, reason)

        if errors:
            return render_record_page(registration, values=values, errors=errors, status=400, revise_mode=True)
        return _do_draft_or_confirm(registration, values, action)

    return render_record_page(registration, revise_mode=request.args.get("revise") == "1")


def _do_draft_or_confirm(registration, values, action):
    registration_id = registration["id"]
    account_id = g.account["id"]
    doctor_id = g.account["doctor_id"]
    try:
        if action == ACTION_DRAFT:
            record_id = db.save_medical_record_draft(
                registration_id, values["diagnosis"], values["prescription"],
                doctor_id=doctor_id, account_id=account_id,
            )
            flash("病历草稿已暂存，病历编号 {}，确认后患者才可见。".format(record_id))
        else:
            existing = db.get_medical_record(registration_id)
            if existing is not None and existing["record_status"] == "confirmed":
                return render_record_page(registration, error=duplicate_message(), status=409)
            if existing is not None:
                record_id = db.confirm_medical_record(
                    registration_id, doctor_id=doctor_id, account_id=account_id
                )
            else:
                # Legacy one-step entry keeps the old smoke scripts and tests working.
                record_id = db.create_medical_record(
                    registration_id, values["diagnosis"], values["prescription"],
                    doctor_id=doctor_id, account_id=account_id,
                )
            flash("病历录入成功并已确认，编号 {}，挂号单已置为已完成。".format(record_id))
    except (db.RegistrationNotFound, db.RegistrationClosed, db.DuplicateMedicalRecord,
            db.ScheduleUnavailable, db.SigningNotAllowed, db.ConsultationNotStarted,
            db.RecordNotConfirmed, db.InvalidTransition) as error:
        return _record_action_error(registration, error)
    except mysql.connector.IntegrityError as error:
        if error.errno == errorcode.ER_DUP_ENTRY:
            return render_record_page(registration, error=duplicate_message(), status=409)
        if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
            return render_record_error("挂号单不存在，可能已被删除。", 404)
        raise
    return redirect(
        url_for("records.record_for_registration", registration_id=registration_id),
        code=303,
    )


def _do_revision(registration, values, reason, *, is_admin=False):
    record = db.get_medical_record(registration["id"])
    if record is None:
        return render_record_error("该挂号单还没有病历，不能修订。", 404)
    if not is_admin and record["doctor_id"] != g.account["doctor_id"]:
        return render_record_error("只能修订本人签署的病历。", 404)
    try:
        version = db.revise_medical_record(
            record["id"], values["diagnosis"], values["prescription"], reason,
            doctor_id=None if is_admin else g.account["doctor_id"],
            account_id=g.account["id"], is_admin=is_admin,
        )
    except (db.RegistrationNotFound, db.RecordNotConfirmed, db.RevisionReasonRequired,
            db.SigningNotAllowed) as error:
        return _record_action_error(registration, error)
    flash("病历已修订至第 {} 版，旧版本已留痕。".format(version))
    return redirect(
        url_for("records.record_for_registration", registration_id=registration["id"]),
        code=303,
    )


def _record_action_error(registration, error):
    if isinstance(error, db.RegistrationNotFound):
        return render_record_error("挂号单不存在或不属于本人排班。", 404)
    if isinstance(error, (db.DuplicateMedicalRecord, db.RecordNotConfirmed)):
        return render_record_page(registration, error=duplicate_message(), status=409)
    if isinstance(error, db.SigningNotAllowed):
        return render_record_page(registration, error="当前医生无病历签署权，不能录入、确认或修订。", status=403)
    if isinstance(error, db.ConsultationNotStarted):
        return render_record_page(registration, error=str(error), status=409)
    if isinstance(error, db.InvalidTransition):
        return render_record_page(registration, error=error.message, status=409)
    return render_record_page(registration, error="挂号状态或医生接诊资格已变更，无法保存病历。", status=409)


def duplicate_message():
    return "该挂号单已录入过病历，一条挂号单只能有一份病历。"


def render_record_page(registration, *, values=None, errors=None, error=None, status=200,
                       revise_mode=False):
    record = db.get_medical_record(registration["id"])
    revisions = db.list_record_revisions(record["id"]) if record else []
    draft_values = values
    if draft_values is None:
        draft_values = {
            "diagnosis": record["diagnosis"] if record else "",
            "prescription": record["prescription"] if record else "",
        }
    return (
        render_template(
            "records/form.html",
            registration=registration,
            record=record,
            revisions=revisions,
            values=draft_values,
            errors=errors or {},
            error=error,
            csrf_token=csrf_token(),
            max_length=TEXT_MAX_LENGTH,
            actions={"draft": ACTION_DRAFT, "confirm": ACTION_CONFIRM, "revise": ACTION_REVISE},
            revise_mode=revise_mode,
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
