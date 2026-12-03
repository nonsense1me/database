import re

from flask import Blueprint, flash, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .forms import csrf_token, require_csrf


patients_blueprint = Blueprint("patients", __name__, url_prefix="/patients")
IDENTITY_FORMAT = re.compile(r"(?:[0-9]{17}[0-9X]|DEMO[0-9]{14})")


def render_directory(query="", *, name="", error=None):
    patients = db.fetch_all(
        """
        SELECT id, name,
               CONCAT('**************',
                      IF(CHAR_LENGTH(identity_number) = 18, RIGHT(identity_number, 4), '****'))
                   AS masked_identity_number
        FROM patients
        WHERE LOCATE(%s, name) > 0 OR %s = ''
        ORDER BY id
        """,
        (query, query),
    )
    return render_template(
        "patients.html",
        patients=patients,
        query=query,
        name=name,
        error=error,
        csrf_token=csrf_token(),
    )


@patients_blueprint.get("")
def directory():
    return render_directory(request.args.get("q", "").strip())


@patients_blueprint.post("")
def create():
    require_csrf("患者表单已失效，请刷新页面后重试。")
    name = request.form.get("name", "").strip()
    identity_number = request.form.get("identity_number", "").strip().upper()
    if not 1 <= len(name) <= 60:
        return render_directory(name=name, error="姓名必填，最多 60 个字符。"), 400
    if not IDENTITY_FORMAT.fullmatch(identity_number):
        return render_directory(
            name=name,
            error="请填写 18 位证件号，或使用 DEMO 加 14 位数字的模拟号码。",
        ), 400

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
        return render_directory(name=name, error="该证件号已登记，请先查询已有档案。"), 409

    flash(f"患者已新增，编号 {patient_id}。")
    return redirect(url_for("patients.directory", q=name), code=303)
