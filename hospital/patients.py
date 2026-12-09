import re

import mysql.connector
from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .auth import credentials_error, insert_account, roles_required
from .forms import booking_context, csrf_token, require_csrf


patients_blueprint = Blueprint("patients", __name__, url_prefix="/patients")
patients_blueprint.before_request(roles_required("registrar")(lambda: None))
IDENTITY_FORMAT = re.compile(r"(?:[0-9]{17}[0-9X]|DEMO[0-9]{14})")
PATIENT_PATH = "/<int(min=1,max=4294967295):patient_id>"
EXPIRED_FORM = "患者表单已失效，请刷新页面后重试。"
PATIENT_NOT_FOUND = "患者档案不存在或已删除。"
IDENTITY_IN_USE = "该证件号已登记，请先查询已有档案。"
PATIENT_HAS_REGISTRATIONS = "该患者已有挂号记录，无法删除。"
PATIENT_HAS_ACCOUNT = "该患者已开通账号，无法删除档案。"
MISSING_DELETE_GRANT = (
    "数据库账号缺少删除患者的权限。请联系管理员重新运行数据库初始化授权任务。"
)


def patient_form_values(*, identity_required):
    name = request.form.get("name", "").strip()
    identity_number = request.form.get("identity_number", "").strip().upper()
    error = None
    if not 1 <= len(name) <= 60:
        error = "姓名必填，最多 60 个字符。"
    elif (identity_required or identity_number) and not IDENTITY_FORMAT.fullmatch(identity_number):
        error = "请填写 18 位证件号，或使用 DEMO 加 14 位数字的模拟号码。"
    return name, identity_number, error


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
    if error:
        return render_creation(booking, name=name, error=error), 400

    try:
        with db.get_db().cursor() as cursor:
            cursor.execute(
                "INSERT INTO patients (name, identity_number) VALUES (%s, %s)",
                (name, identity_number),
            )
            patient_id = cursor.lastrowid
    except IntegrityError as error:
        if error.errno != errorcode.ER_DUP_ENTRY:
            raise
        return render_creation(booking, name=name, error=IDENTITY_IN_USE), 409

    flash(f"患者已新增，编号 {patient_id}。")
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


@patients_blueprint.route(PATIENT_PATH + "/account", methods=["GET", "POST"])
def create_account(patient_id):
    if request.method == "POST":
        require_csrf(EXPIRED_FORM)
    patient = db.get_patient(patient_id)
    if patient is None:
        return render_directory(error=PATIENT_NOT_FOUND), 404
    if patient["has_account"]:
        return render_account(patient, error="该患者已有登录账号。"), 409
    if request.method != "POST":
        return render_account(patient)

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    error = credentials_error(username, password)
    if error is None and password != request.form.get("password_confirmation"):
        error = "两次输入的密码不一致。"
    if error:
        return render_account(patient, username=username, error=error), 400
    try:
        insert_account(username, password, "patient", patient_id=patient_id)
    except IntegrityError as error:
        if error.errno == errorcode.ER_DUP_ENTRY:
            return render_account(patient, username=username, error="用户名已存在或该患者已有账号。"), 409
        if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
            return render_directory(error=PATIENT_NOT_FOUND), 404
        raise

    flash(f"已为患者 {patient['name']} 开通登录账号。")
    return redirect(url_for("patients.directory", q=patient["name"]), code=303)


def render_account(patient, *, username="", error=None):
    return render_template("patient_account.html", patient=patient, username=username, error=error)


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
