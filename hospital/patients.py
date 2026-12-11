import re

import mysql.connector
from flask import Blueprint, current_app, flash, g, make_response, redirect, render_template, request, session, url_for
from mysql.connector import IntegrityError, errorcode
from werkzeug.security import generate_password_hash

from . import db
from .account_lifecycle import IDENTITY_ERROR, insert_account_hash, issue_token, redeem_token
from .audit import write_audit
from .auth import ROLE_HOME, credentials_error, roles_required
from .forms import booking_context, csrf_token, read_id, require_csrf
from .settings import rule


patients_blueprint = Blueprint("patients", __name__, url_prefix="/patients")
patients_blueprint.before_request(roles_required("registrar")(lambda: None))
patient_onboarding = Blueprint("patient_onboarding", __name__, url_prefix="/patient")
patient_admin = Blueprint("patient_admin", __name__, url_prefix="/admin/patients")
patient_admin.before_request(roles_required("admin")(lambda: None))
IDENTITY_FORMAT = re.compile(r"(?:[0-9]{17}[0-9X]|DEMO[0-9]{14})")
PHONE_FORMAT = re.compile(r"\+?[0-9]{7,15}")
PATIENT_PATH = "/<int(min=1,max=4294967295):patient_id>"
EXPIRED_FORM = "患者表单已失效，请刷新页面后重试。"
PATIENT_NOT_FOUND = "患者档案不存在或已删除。"
IDENTITY_IN_USE = "该证件号已登记，请先查询已有档案。"
PATIENT_HAS_REGISTRATIONS = "该患者已有挂号记录，无法删除。"
PATIENT_HAS_ACCOUNT = "该患者已开通账号，无法删除档案。"
MISSING_DELETE_GRANT = (
    "数据库账号缺少删除患者的权限。请联系管理员重新运行数据库初始化授权任务。"
)
SIGNUP_RESULT = "开户申请已提交。请尝试使用刚填写的账号登录；如无法登录，可携带证件到挂号窗口核验。"
INVALID_CREDENTIAL = "凭据无法使用，请核对输入，或到挂号窗口重新领取。"


@patient_admin.get("/frozen")
def frozen():
    patients = db.fetch_all("""
        SELECT id, name, booking_banned_until FROM patients
        WHERE booking_banned_until > CURRENT_TIMESTAMP ORDER BY booking_banned_until, id
    """)
    return render_template("frozen_patients.html", patients=patients)


@patient_admin.post(PATIENT_PATH + "/unfreeze")
def unfreeze(patient_id):
    require_csrf(EXPIRED_FORM)
    reason = request.form.get("reason", "").strip()
    if not 1 <= len(reason) <= 200:
        return render_template("error.html", message="请填写解封原因，最多 200 字。"), 400
    with db.transaction() as cursor:
        cursor.execute("""
            SELECT booking_banned_until > CURRENT_TIMESTAMP AS is_frozen
            FROM patients WHERE id = %s FOR UPDATE
        """, (patient_id,))
        patient = cursor.fetchone()
        if patient is None:
            return render_template("error.html", message=PATIENT_NOT_FOUND), 404
        if not patient["is_frozen"]:
            return render_template("error.html", message="该患者当前没有待解除的冻结。"), 409
        cursor.execute("""
            UPDATE patients SET booking_banned_until = NULL, no_show_count = 0,
                unfrozen_at = CURRENT_TIMESTAMP, unfrozen_by = %s, unfreeze_reason = %s
            WHERE id = %s
        """, (g.account["id"], reason, patient_id))
        write_audit(cursor, "patient.unfreeze", "patient", patient_id)
    flash("患者的线上预约冻结已解除。")
    return redirect(url_for("patient_admin.frozen"), code=303)


def patient_form_values(*, identity_required):
    name = request.form.get("name", "").strip()
    identity_number = request.form.get("identity_number", "").strip().upper()
    error = None
    if not 1 <= len(name) <= 60:
        error = "姓名必填，最多 60 个字符。"
    elif (identity_required or identity_number) and not IDENTITY_FORMAT.fullmatch(identity_number):
        error = "请填写 18 位证件号，或使用 DEMO 加 14 位数字的模拟号码。"
    return name, identity_number, error


def patient_credentials_from_form():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    error = credentials_error(username, password)
    if error is None and password != request.form.get("password_confirmation"):
        error = "两次输入的密码不一致。"
    return username, password, error


def render_signup(*, name="", username="", error=None, status=200):
    response = make_response(
        render_template("patient_signup.html", name=name, username=username, error=error), status,
    )
    response.cache_control.no_store = True
    return response


@patient_onboarding.route("/activate", methods=["GET", "POST"])
def activate():
    error = None
    status = 200
    if request.method == "POST":
        require_csrf(EXPIRED_FORM)
        username, password, error = patient_credentials_from_form()
        patient_id = read_id(request.form, "patient_id")
        if not error and patient_id is None:
            error = INVALID_CREDENTIAL
        if not error:
            try:
                with db.transaction() as cursor:
                    account_id = redeem_token(
                        cursor, "activate", request.form.get("credential", "").strip(),
                        password, patient_id=patient_id, username=username,
                    )
            except IntegrityError as conflict:
                if conflict.errno != errorcode.ER_DUP_ENTRY:
                    raise
                account_id = None
            if account_id is not None:
                session.clear()
                flash("患者账号已开通，请登录。")
                return redirect(url_for("auth.login", role="patient"), code=303)
            error = INVALID_CREDENTIAL
        status = 400
    response = make_response(
        render_template("account_credential.html", kind="activate", patient_archive=True, error=error), status,
    )
    response.cache_control.no_store = True
    return response


@patient_onboarding.route("/register", methods=["GET", "POST"])
def register():
    if g.account:
        return redirect(url_for(ROLE_HOME[g.account["role"]]), code=303)
    if request.method == "GET":
        return render_signup()

    require_csrf(EXPIRED_FORM)
    name, identity_number, profile_error = patient_form_values(identity_required=True)
    username, password, account_error = patient_credentials_from_form()
    phone_number = request.form.get("phone_number", "").strip()
    error = profile_error or account_error
    if error is None and not PHONE_FORMAT.fullmatch(phone_number):
        error = "请填写 7 至 15 位联系电话，可在开头加 + 和国际区号。"
    if error:
        return render_signup(name=name, username=username, error=error, status=400)

    # Hash before looking up existing records so both new and duplicate requests
    # do the same password work. A public request never attaches to an old ID.
    password_hash = generate_password_hash(password)
    try:
        with db.transaction() as cursor:
            cursor.execute(
                """
                INSERT INTO patients (name, identity_number, phone_number, verification_status)
                VALUES (%s, %s, %s, 'online_unverified')
                """,
                (name, identity_number, phone_number),
            )
            insert_account_hash(cursor, username, password_hash, "patient", patient_id=cursor.lastrowid)
    except IntegrityError as error:
        if error.errno != errorcode.ER_DUP_ENTRY:
            raise
    flash(SIGNUP_RESULT)
    return redirect(url_for("auth.login", role="patient"), code=303)


def render_directory(query="", *, name="", error=None):
    return render_template(
        "patients.html",
        patients=db.list_patients(query),
        query=query,
        name=name,
        error=error,
        booking=None,
        csrf_token=csrf_token(),
    )


def render_creation(booking, *, name="", error=None):
    if booking["schedule"] is None:
        return render_directory(name=name, error=error)
    return render_template(
        "patient_new.html",
        booking=booking,
        name=name,
        error=error,
        csrf_token=csrf_token(),
    )


def render_edit(patient, *, name, error=None):
    return render_template(
        "patient_edit.html",
        patient=patient,
        name=name,
        error=error,
        csrf_token=csrf_token(),
    )


@patients_blueprint.get("")
def directory():
    return render_directory(request.args.get("q", "").strip())


@patients_blueprint.get("/new")
def new_from_booking():
    booking = booking_context(request.args)
    if booking["schedule"] is None:
        return redirect(url_for("patients.directory"))
    return render_creation(booking)


@patients_blueprint.post("")
def create():
    require_csrf(EXPIRED_FORM)
    booking = booking_context(request.form)
    name, identity_number, error = patient_form_values(identity_required=True)
    phone_number = request.form.get("phone_number", "").strip()
    if not error and phone_number and not PHONE_FORMAT.fullmatch(phone_number):
        error = "请填写 7 至 15 位联系电话，可在开头加 + 和国际区号。"
    if error:
        return render_creation(booking, name=name, error=error), 400

    try:
        with db.get_db().cursor() as cursor:
            cursor.execute(
                "INSERT INTO patients (name, identity_number, phone_number) VALUES (%s, %s, %s)",
                (name, identity_number, phone_number or None),
            )
            patient_id = cursor.lastrowid
    except IntegrityError as error:
        if error.errno != errorcode.ER_DUP_ENTRY:
            raise
        return render_creation(booking, name=name, error=IDENTITY_IN_USE), 409

    flash(f"患者已新增，编号 {patient_id}。已建立档案，患者账号待开通。")
    if booking["schedule"] is not None:
        return redirect(url_for("index", patient_id=patient_id, _anchor="booking-heading", **booking), code=303)
    return redirect(url_for("patients.directory", q=name), code=303)


@patients_blueprint.route(PATIENT_PATH + "/edit", methods=["GET", "POST"])
def edit(patient_id):
    if request.method == "POST":
        require_csrf(EXPIRED_FORM)
    patient = db.get_patient(patient_id)
    if patient is None:
        return render_directory(error=PATIENT_NOT_FOUND), 404
    if request.method != "POST":
        return render_edit(patient, name=patient["name"])

    name, identity_number, error = patient_form_values(identity_required=False)
    if error:
        return render_edit(patient, name=name, error=error), 400
    try:
        updated = db.update_patient(patient_id, name, identity_number)
    except IntegrityError as error:
        if error.errno != errorcode.ER_DUP_ENTRY:
            raise
        return render_edit(patient, name=name, error=IDENTITY_IN_USE), 409
    if not updated and db.get_patient(patient_id) is None:
        return render_directory(error=PATIENT_NOT_FOUND), 404

    flash(f"患者资料已更新，编号 {patient_id}。")
    return redirect(url_for("patients.directory", q=name), code=303)


@patients_blueprint.post(PATIENT_PATH + "/verify")
def verify(patient_id):
    require_csrf(EXPIRED_FORM)
    patient = db.get_patient(patient_id)
    if patient is None:
        return render_directory(error=PATIENT_NOT_FOUND), 404
    if patient["verification_status"] == "online_unverified":
        identity_number = request.form.get("identity_number", "").strip().upper()
        phone_number = request.form.get("phone_number", "").strip()
        if not IDENTITY_FORMAT.fullmatch(identity_number) or not PHONE_FORMAT.fullmatch(phone_number):
            return render_edit(patient, name=patient["name"], error="请填写核验所需的证件号和联系电话。"), 400
        if not db.verify_online_patient(patient_id, identity_number, phone_number):
            return render_edit(patient, name=patient["name"], error="核验未通过，请核对证件和登记联系方式。"), 409
    flash("患者身份已核验，可以按普通预约规则挂号。")
    return redirect(url_for("patients.edit", patient_id=patient_id), code=303)


@patients_blueprint.route(PATIENT_PATH + "/account", methods=["GET", "POST"])
def create_account(patient_id):
    return issue_credential(patient_id, "activate")


@patients_blueprint.route(PATIENT_PATH + "/password-reset", methods=["GET", "POST"])
def issue_password_reset(patient_id):
    return issue_credential(patient_id, "reset")


def issue_credential(patient_id, kind):
    if request.method == "POST":
        require_csrf(EXPIRED_FORM)
    patient = db.get_patient(patient_id)
    if patient is None:
        return render_directory(error=PATIENT_NOT_FOUND), 404
    if bool(patient["has_account"]) != (kind == "reset"):
        error = "该患者已有登录账号，请走密码重置。" if kind == "activate" else "请先为患者签发激活码。"
        return render_account(patient, kind, error=error, status=409)
    if request.method != "POST":
        return render_account(patient, kind)

    identity_number = request.form.get("identity_number", "").strip().upper()
    phone_number = request.form.get("phone_number", "").strip()
    if not IDENTITY_FORMAT.fullmatch(identity_number) or not PHONE_FORMAT.fullmatch(phone_number):
        return render_account(patient, kind, error="请填写核验所需的证件号和联系电话。", status=400)
    code = issue_verified_credential(patient_id, kind, identity_number, phone_number)
    if code is None:
        return render_account(patient, kind, error=IDENTITY_ERROR, status=409)
    return render_account(db.get_patient(patient_id), kind, code=code)


def issue_verified_credential(patient_id, kind, identity_number, phone_number):
    with db.transaction() as cursor:
        cursor.execute(
            """
            SELECT phone_number, verification_status FROM patients
            WHERE id = %s AND identity_number = %s
              AND (phone_number IS NULL OR phone_number = %s)
            FOR UPDATE
            """,
            (patient_id, identity_number, phone_number),
        )
        patient = cursor.fetchone()
        if patient is None:
            return None
        cursor.execute("SELECT id FROM sys_accounts WHERE patient_id = %s FOR UPDATE", (patient_id,))
        account = cursor.fetchone()
        if kind == "activate":
            if account is not None or patient["verification_status"] != "verified":
                return None
            credential = issue_token(cursor, kind, patient_id=patient_id)
        else:
            if account is None:
                return None
            credential = issue_token(cursor, kind, account_id=account["id"])
        if credential and (patient["phone_number"] is None or patient["verification_status"] == "online_unverified"):
            cursor.execute(
                "UPDATE patients SET phone_number = %s, verification_status = 'verified' WHERE id = %s",
                (phone_number, patient_id),
            )
            write_audit(cursor, "patient.verify", "patient", patient_id)
        return credential


def render_account(patient, kind, *, code=None, error=None, status=200):
    expires = f"{rule('token.activate_ttl_hours')} 小时" if kind == "activate" else f"{rule('token.reset_ttl_mins')} 分钟"
    response = make_response(
        render_template("patient_account.html", patient=patient, kind=kind, code=code, expires=expires, error=error),
        status,
    )
    response.cache_control.no_store = True
    return response


@patients_blueprint.post(PATIENT_PATH + "/delete")
def delete(patient_id):
    require_csrf(EXPIRED_FORM)
    try:
        removed = db.delete_patient(patient_id)
    except IntegrityError as error:
        if error.errno not in (errorcode.ER_ROW_IS_REFERENCED, errorcode.ER_ROW_IS_REFERENCED_2):
            raise
        patient = db.get_patient(patient_id)
        message = PATIENT_HAS_ACCOUNT if patient and patient["has_account"] else PATIENT_HAS_REGISTRATIONS
        return render_directory(error=message), 409
    except mysql.connector.Error as error:
        if error.errno == errorcode.ER_TABLEACCESS_DENIED_ERROR:
            current_app.logger.error("patients 表缺少 DELETE 授权", exc_info=error)
            return render_directory(error=MISSING_DELETE_GRANT), 503
        raise
    if not removed:
        return render_directory(error=PATIENT_NOT_FOUND), 404

    flash(f"患者已删除，编号 {patient_id}。")
    return redirect(url_for("patients.directory"), code=303)
