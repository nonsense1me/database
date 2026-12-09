import re

import mysql.connector
from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .forms import booking_context, csrf_token, require_csrf


patients_blueprint = Blueprint("patients", __name__, url_prefix="/patients")
IDENTITY_FORMAT = re.compile(r"(?:[0-9]{17}[0-9X]|DEMO[0-9]{14})")
PATIENT_PATH = "/<int(min=1,max=4294967295):patient_id>"
EXPIRED_FORM = "患者表单已失效，请刷新页面后重试。"
PATIENT_NOT_FOUND = "患者档案不存在或已删除。"
IDENTITY_IN_USE = "该证件号已登记，请先查询已有档案。"
PATIENT_HAS_REGISTRATIONS = "该患者已有挂号记录，无法删除。"
MISSING_DELETE_GRANT = (
    "应用账号没有 patients 表的 DELETE 权限，无法删除患者。"
    "请用 MySQL 管理员执行：GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'127.0.0.1';"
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


@patients_blueprint.post(PATIENT_PATH + "/delete")
def delete(patient_id):
    require_csrf(EXPIRED_FORM)
    try:
        removed = db.delete_patient(patient_id)
    except IntegrityError as error:
        if error.errno not in (errorcode.ER_ROW_IS_REFERENCED, errorcode.ER_ROW_IS_REFERENCED_2):
            raise
        return render_directory(error=PATIENT_HAS_REGISTRATIONS), 409
    except mysql.connector.Error as error:
        # 1142：应用账号没有 patients 表的 DELETE 权限，通常是初始化时漏了第 3 步授权
        if error.errno == errorcode.ER_TABLEACCESS_DENIED_ERROR:
            current_app.logger.error("patients 表缺少 DELETE 授权", exc_info=error)
            return render_directory(error=MISSING_DELETE_GRANT), 503
        raise
    if not removed:
        return render_directory(error=PATIENT_NOT_FOUND), 404

    flash(f"患者已删除，编号 {patient_id}。")
    return redirect(url_for("patients.directory"), code=303)
