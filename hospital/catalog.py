"""科室与医生维护模块（负责人：小孙）。

提供科室、医生的新增、查询和编辑。数据库是最后一道防线：科室重名由
``departments.name`` 的唯一约束拦截，医生指向不存在的科室由外键拦截，这里把这两种
情况转成看得懂的提示。系统不提供删除，已有的排班和挂号记录始终能找到对应的医生和科室。
"""
import mysql.connector
from flask import Blueprint, flash, redirect, render_template, request, url_for
from mysql.connector import errorcode

from . import db
from .forms import csrf_token, require_csrf

bp = Blueprint("catalog", __name__)

NAME_MAX_LENGTH = 60  # departments.name、doctors.name、doctors.title 都是 VARCHAR(60)
MAX_ID = 4_294_967_295
COMMON_TITLES = ("主任医师", "副主任医师", "主治医师", "住院医师")
# MySQL 对权限较小的账号返回通用的 1216，否则返回 1452；都表示外键指向的行不存在。
MISSING_PARENT_ROW = (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2)


def clean_text(value):
    """Trim the value and collapse inner whitespace, so “内  科 ” and “内 科” are one name."""
    return " ".join((value or "").split())


def text_error(value, label):
    if not value:
        return "请填写{}。".format(label)
    if len(value) > NAME_MAX_LENGTH:
        return "{}不能超过 {} 个字。".format(label, NAME_MAX_LENGTH)
    return None


def read_id(values, name):
    value = values.get(name, type=int)
    if value is not None and 0 < value <= MAX_ID:
        return value
    return None


def render_error(message, status):
    return render_template("catalog/error.html", message=message), status


# ---------- 科室 ----------


@bp.get("/departments")
def list_departments():
    keyword = clean_text(request.args.get("q"))[:NAME_MAX_LENGTH]
    return render_template(
        "catalog/departments.html",
        departments=db.list_departments(keyword or None),
        keyword=keyword,
    )


@bp.route("/departments/new", methods=["GET", "POST"])
def new_department():
    return department_form(None)


@bp.route("/departments/<int:department_id>/edit", methods=["GET", "POST"])
def edit_department(department_id):
    department = db.get_department(department_id) if 0 < department_id <= MAX_ID else None
    if department is None:
        return render_error("科室不存在，请从科室列表重新选择。", 404)
    return department_form(department)


def department_form(department):
    """Show or save the department form; ``department`` is None when adding."""
    if request.method != "POST":
        return render_department_form(department, department["name"] if department else "")
    require_csrf("表单已失效，请返回上一页刷新后重试。")

    name = clean_text(request.form.get("name"))
    error = text_error(name, "科室名称")
    if error:
        return render_department_form(department, name, error, 400)

    try:
        if department is None:
            db.create_department(name)
        else:
            db.rename_department(department["id"], name)
    except mysql.connector.IntegrityError as exc:
        if exc.errno != errorcode.ER_DUP_ENTRY:
            raise
        error = "科室名称“{}”已存在，请换一个名称。".format(name)
        return render_department_form(department, name, error, 409)

    flash("科室“{}”已{}。".format(name, "添加" if department is None else "更新"))
    return redirect(url_for("catalog.list_departments"), code=303)


def render_department_form(department, name, error=None, status=200):
    return (
        render_template(
            "catalog/department_form.html",
            department=department,
            name=name,
            error=error,
            csrf_token=csrf_token(),
            max_length=NAME_MAX_LENGTH,
        ),
        status,
    )


# ---------- 医生 ----------


@bp.get("/doctors")
def list_doctors():
    department_id = read_id(request.args, "department")
    keyword = clean_text(request.args.get("q"))[:NAME_MAX_LENGTH]
    return render_template(
        "catalog/doctors.html",
        departments=db.list_departments(),
        doctors=db.list_doctors(department_id, keyword or None),
        department_id=department_id,
        keyword=keyword,
    )


@bp.route("/doctors/new", methods=["GET", "POST"])
def new_doctor():
    if request.method != "POST":
        # 从某个科室的医生列表点“新增医生”时，预先选中那个科室。
        values = {"name": "", "title": "", "department_id": read_id(request.args, "department")}
        return render_doctor_form(None, values)
    require_csrf("表单已失效，请返回上一页刷新后重试。")

    values, errors = parse_doctor_form(request.form)
    if errors:
        return render_doctor_form(None, values, errors, 400)
    try:
        db.create_doctor(values["name"], values["title"], values["department_id"])
    except mysql.connector.IntegrityError as exc:
        if exc.errno not in MISSING_PARENT_ROW:
            raise
        return render_doctor_form(None, values, unknown_department(), 400)

    flash("医生“{}”已添加。".format(values["name"]))
    return redirect(url_for("catalog.list_doctors"), code=303)


@bp.route("/doctors/<int:doctor_id>/edit", methods=["GET", "POST"])
def edit_doctor(doctor_id):
    doctor = db.get_doctor(doctor_id) if 0 < doctor_id <= MAX_ID else None
    if doctor is None:
        return render_error("医生不存在，请从医生列表重新选择。", 404)
    if request.method != "POST":
        return render_doctor_form(doctor, doctor)
    require_csrf("表单已失效，请返回上一页刷新后重试。")

    values, errors = parse_doctor_form(request.form)
    if errors:
        return render_doctor_form(doctor, values, errors, 400)
    try:
        db.update_doctor(doctor_id, values["name"], values["title"], values["department_id"])
    except db.DoctorNotFound:
        return render_error("医生不存在，请从医生列表重新选择。", 404)
    except db.DoctorHasSchedules:
        # 重新读取：排班可能是在打开表单之后才加上的，页面要按最新状态锁定科室。
        doctor = db.get_doctor(doctor_id)
        values["department_id"] = doctor["department_id"]
        errors = {"department_id": "该医生已有排班，暂不允许更换科室，本次修改没有保存。"}
        return render_doctor_form(doctor, values, errors, 409)
    except mysql.connector.IntegrityError as exc:
        if exc.errno not in MISSING_PARENT_ROW:
            raise
        return render_doctor_form(doctor, values, unknown_department(), 400)

    flash("医生“{}”的信息已更新。".format(values["name"]))
    return redirect(url_for("catalog.list_doctors"), code=303)


def parse_doctor_form(form):
    """Return ``(values, errors)``; errors are keyed by field name."""
    values = {
        "name": clean_text(form.get("name")),
        "title": clean_text(form.get("title")),
        "department_id": read_id(form, "department_id"),
    }
    errors = {}
    for field, label in (("name", "医生姓名"), ("title", "职称")):
        error = text_error(values[field], label)
        if error:
            errors[field] = error
    if values["department_id"] is None:
        errors["department_id"] = "请选择所属科室。"
    return values, errors


def unknown_department():
    return {"department_id": "所选科室不存在，请重新选择。"}


def render_doctor_form(doctor, values, errors=None, status=200):
    return (
        render_template(
            "catalog/doctor_form.html",
            doctor=doctor,
            values=values,
            errors=errors or {},
            departments=db.list_departments(),
            titles=COMMON_TITLES,
            csrf_token=csrf_token(),
            max_length=NAME_MAX_LENGTH,
        ),
        status,
    )
