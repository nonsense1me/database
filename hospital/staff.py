from flask import Blueprint, flash, redirect, render_template, request, url_for
from mysql.connector import IntegrityError, errorcode

from . import db
from .account_lifecycle import revoke_account_tokens
from .audit import write_audit
from .auth import roles_required
from .forms import read_id, read_fee, require_csrf
from .patients import IDENTITY_FORMAT


bp = Blueprint("staff", __name__, url_prefix="/staff")
bp.before_request(roles_required("admin")(lambda: None))
STAFF_PATH = "/<int(min=1,max=4294967295):staff_id>"
CATEGORIES = {
    "doctor": "医", "nurse": "护", "pharmacist": "药", "technician": "技",
    "administration": "管", "support": "工",
}
EMPLOYMENT = {"established": "在编", "contract": "合同制", "resident": "规培生", "intern": "实习生"}
STATUSES = {"active": "在职", "on_leave": "休假", "departed": "离职"}
STAFF_COLUMNS = f"""
    SELECT st.id, st.staff_no, st.name, st.staff_category, st.title, st.department_id,
           st.employment_type, st.status, dept.name AS department_name,
           d.id AS doctor_id, d.license_no, d.registration_fee, d.can_schedule, d.can_sign_record,
           {db.masked_identity('st.id_card')}
    FROM staff AS st
    JOIN departments AS dept ON dept.id = st.department_id
    LEFT JOIN doctors AS d ON d.staff_id = st.id
"""


@bp.get("")
def directory():
    department = read_id(request.args, "department")
    category = request.args.get("category")
    status = request.args.get("status")
    category = category if category in CATEGORIES else None
    status = status if status in STATUSES else None
    employees = db.fetch_all(
        STAFF_COLUMNS + """
        WHERE (%s IS NULL OR st.department_id = %s)
          AND (%s IS NULL OR st.staff_category = %s)
          AND (%s IS NULL OR st.status = %s)
        ORDER BY st.staff_no
        """,
        (department, department, category, category, status, status),
    )
    return render_template(
        "staff_list.html", employees=employees, departments=db.list_departments(),
        department=department, category=category, status=status,
        categories=CATEGORIES, statuses=STATUSES, employment=EMPLOYMENT,
    )


@bp.route("/new", methods=["GET", "POST"])
@bp.route(STAFF_PATH + "/edit", methods=["GET", "POST"])
def edit(staff_id=None):
    employee = None
    if staff_id is not None:
        employee = db.fetch_one(STAFF_COLUMNS + " WHERE st.id = %s", (staff_id,))
        if employee is None:
            return render_template("error.html", message="职工档案不存在。"), 404
    if request.method != "POST":
        return render_form(employee, employee or {
            "staff_category": "doctor", "employment_type": "contract",
            "status": "active", "can_schedule": True, "can_sign_record": True,
        })

    require_csrf("职工表单已失效，请刷新页面后重试。")
    values, error = parse_form(request.form, employee)
    if error:
        return render_form(employee, values, error, 400)
    try:
        save(staff_id, values)
    except IntegrityError as exc:
        if exc.errno == errorcode.ER_DUP_ENTRY:
            return render_form(employee, values, "工号、证件号或执业证号已存在。", 409)
        if exc.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
            return render_form(employee, values, "所选科室不存在。", 400)
        raise
    except ValueError:
        return render_form(employee, values, "已有医生档案的职工须保留医类岗位，可调整在职状态。", 409)

    flash("职工档案已保存。")
    return redirect(url_for("staff.directory"), code=303)


def render_form(employee, values, error=None, status=200):
    return render_template(
        "staff_form.html", employee=employee, values=values, error=error,
        departments=db.list_departments(), categories=CATEGORIES,
        statuses=STATUSES, employment=EMPLOYMENT,
    ), status


def parse_form(form, employee):
    values = {field: form.get(field, "").strip() for field in (
        "staff_no", "name", "id_card", "staff_category", "title", "employment_type", "status", "license_no",
    )}
    values["id_card"] = values["id_card"].upper()
    values["department_id"] = read_id(form, "department_id")
    values["registration_fee"] = read_fee(form)
    values["can_schedule"] = form.get("can_schedule") == "1" and values["employment_type"] not in ("resident", "intern")
    values["can_sign_record"] = None
    if values["employment_type"] in ("resident", "intern"):
        values["can_sign_record"] = False
    elif "can_sign_record" in form:
        values["can_sign_record"] = "1" in form.getlist("can_sign_record")

    if not all(0 < len(values[field]) <= maximum for field, maximum in (
        ("staff_no", 32), ("name", 60), ("title", 60),
    )):
        return values, "请填写有效工号、姓名和职称。"
    if values["staff_no"].upper().startswith("LEGACY-") and (
        employee is None or values["staff_no"] != employee["staff_no"]
    ):
        return values, "LEGACY- 工号前缀保留给旧库迁移。"
    if (values["id_card"] or employee is None) and not IDENTITY_FORMAT.fullmatch(values["id_card"]):
        return values, "请填写 18 位证件号或 DEMO 加 14 位数字的模拟号码。"
    if (values["department_id"] is None or values["staff_category"] not in CATEGORIES
            or values["employment_type"] not in EMPLOYMENT or values["status"] not in STATUSES):
        return values, "请选择有效的科室、岗位、用工类型和状态。"
    if values["staff_category"] == "doctor" and (values["registration_fee"] is None or len(values["license_no"]) > 40):
        return values, "挂号费须在 0 至 999999.99 元之间，执业证号最多 40 字符。"
    return values, None


def save(staff_id, values):
    fields = ("staff_no", "name", "id_card", "department_id", "staff_category", "title", "employment_type", "status")
    parameters = tuple(values[field] or None for field in fields)
    with db.transaction() as cursor:
        if staff_id is None:
            cursor.execute(
                """
                INSERT INTO staff (staff_no, name, id_card, department_id, staff_category, title, employment_type, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                parameters,
            )
            staff_id = cursor.lastrowid
        else:
            cursor.execute("SELECT status FROM staff WHERE id = %s FOR UPDATE", (staff_id,))
            previous = cursor.fetchone()
            cursor.execute("SELECT id FROM doctors WHERE staff_id = %s FOR UPDATE", (staff_id,))
            if cursor.fetchone() and values["staff_category"] != "doctor":
                raise ValueError
            cursor.execute(
                """
                UPDATE staff SET staff_no = %s, name = %s, id_card = COALESCE(%s, id_card),
                    department_id = %s, staff_category = %s, title = %s, employment_type = %s, status = %s
                WHERE id = %s
                """,
                (*parameters, staff_id),
            )
            if previous and previous["status"] != "departed" and values["status"] == "departed":
                cursor.execute("SELECT id FROM sys_accounts WHERE staff_id = %s FOR UPDATE", (staff_id,))
                account = cursor.fetchone()
                if account:
                    cursor.execute("UPDATE sys_accounts SET session_version = session_version + 1 WHERE id = %s", (account["id"],))
                    revoke_account_tokens(cursor, account["id"])
                write_audit(cursor, "staff.depart", "staff", staff_id)
            if previous and previous["status"] != values["status"]:
                write_audit(cursor, "staff.status.change", "staff", staff_id,
                            details={"from": previous["status"], "to": values["status"]})
        if values["staff_category"] == "doctor":
            # Update by staff ID. An independently duplicated license must raise
            # a unique-key error instead of updating its existing owner.
            cursor.execute("SELECT id, can_schedule, can_sign_record FROM doctors WHERE staff_id = %s FOR UPDATE", (staff_id,))
            doctor = cursor.fetchone()
            can_sign = values["can_sign_record"]
            if can_sign is None:
                can_sign = bool(doctor["can_sign_record"]) if doctor else True
            permissions = {"can_schedule": values["can_schedule"], "can_sign_record": can_sign}
            doctor_fields = (values["license_no"] or None, values["registration_fee"], *permissions.values())
            if doctor:
                cursor.execute(
                    "UPDATE doctors SET license_no = %s, registration_fee = %s, can_schedule = %s, can_sign_record = %s WHERE id = %s",
                    (*doctor_fields, doctor["id"]),
                )
                changes = {field: {"from": bool(doctor[field]), "to": enabled}
                           for field, enabled in permissions.items() if bool(doctor[field]) != enabled}
                if changes:
                    write_audit(cursor, "staff.permissions.change", "staff", staff_id, details=changes)
            else:
                cursor.execute(
                    "INSERT INTO doctors (license_no, registration_fee, can_schedule, can_sign_record, staff_id) VALUES (%s, %s, %s, %s, %s)",
                    (*doctor_fields, staff_id),
                )
