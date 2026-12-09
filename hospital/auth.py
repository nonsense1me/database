"""Role-specific logins and access checks for patients and staff."""

from functools import wraps

import click
from flask import Blueprint, abort, g, redirect, render_template, request, session, url_for
from flask.cli import with_appcontext
from mysql.connector import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import db
from .forms import require_csrf


bp = Blueprint("auth", __name__)
ROLE_HOME = {
    "patient": "patient_booking",
    "admin": "schedules.directory",
    "registrar": "index",
    "doctor": "records.list_records",
}
ROLE_LABELS = {
    "patient": "患者",
    "registrar": "挂号员",
    "doctor": "接诊医生",
    "admin": "管理员",
}
STAFF_ROLES = ("admin", "registrar", "doctor")
DUMMY_HASH = generate_password_hash("invalid-credentials")


def account_query(clause, value):
    return db.fetch_one(
        f"""
        SELECT a.id, a.username, a.password_hash, a.role, COALESCE(p.name, st.name) AS name,
               p.id AS patient_id, d.id AS doctor_id
        FROM sys_accounts AS a
        LEFT JOIN patients AS p ON p.id = a.patient_id
        LEFT JOIN staff AS st ON st.id = a.staff_id
        LEFT JOIN doctors AS d ON d.staff_id = st.id
        WHERE {clause} = %s AND (
            (a.role = 'patient' AND p.id IS NOT NULL)
            OR (a.role <> 'patient' AND st.status = 'active'
                AND (a.role <> 'doctor' OR (d.id IS NOT NULL AND {db.ACTIVE_DOCTOR})))
        )
        """,
        (value,),
    )


@bp.before_app_request
def load_account():
    account_id = session.get("account_id")
    g.account = account_query("a.id", account_id) if account_id is not None else None


@bp.after_app_request
def protect_account_pages(response):
    if g.get("account") is not None or request.endpoint in {"auth.login", "auth.logout"}:
        response.cache_control.no_store = True
    return response


def roles_required(*roles):
    def decorate(view):
        @wraps(view)
        def guarded(*args, **kwargs):
            if g.account is None:
                return redirect(url_for("auth.login"), code=303)
            if g.account["role"] not in roles:
                abort(403, "当前账号无权访问此页面。")
            return view(*args, **kwargs)
        return guarded
    return decorate


@bp.route("/login", methods=["GET", "POST"])
@bp.route("/login/<role>", methods=["GET", "POST"])
def login(role=None):
    if role is not None and role not in ROLE_HOME:
        abort(404)
    if g.account is not None:
        return redirect(url_for(ROLE_HOME[g.account["role"]]), code=303)
    if request.method == "POST":
        require_csrf("登录表单已失效，请刷新页面后重试。")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        account = account_query("a.username", username) if 0 < len(username) <= 60 else None
        password_hash = account["password_hash"] if account else DUMMY_HASH
        valid_password = len(password) <= 256 and check_password_hash(password_hash, password)
        if valid_password and account and (role is None or role == account["role"]):
            session.clear()
            session["account_id"] = account["id"]
            return redirect(url_for(ROLE_HOME[account["role"]]), code=303)
        return render_template("login.html", role=role, error="无法使用此账号登录所选入口，请核对身份、账号和密码。"), 401
    return render_template("login.html", role=role)


@bp.post("/logout")
def logout():
    require_csrf("退出表单已失效，请刷新页面后重试。")
    session.clear()
    return redirect(url_for("landing"), code=303)


@click.command("create-account")
@click.argument("staff_no")
@click.argument("username")
@click.argument("role", type=click.Choice(STAFF_ROLES))
@click.password_option(confirmation_prompt=True)
@with_appcontext
def create_account(staff_no, username, role, password):
    """Create a login linked to an existing staff number."""
    error = credentials_error(username, password)
    if error:
        raise click.ClickException(error)
    staff = db.fetch_one(
        f"""
        SELECT st.id
        FROM staff AS st LEFT JOIN doctors AS d ON d.staff_id = st.id
        WHERE st.staff_no = %s AND st.status = 'active'
          AND (%s <> 'doctor' OR (d.id IS NOT NULL AND {db.ACTIVE_DOCTOR}))
        """,
        (staff_no, role),
    )
    if staff is None:
        raise click.ClickException("职工不存在、当前不在职，或不具备独立接诊资格。")
    try:
        insert_account(username, password, role, staff_id=staff["id"])
    except IntegrityError as error:
        raise click.ClickException("用户名已存在或该职工已有账号。") from error
    click.echo("账号已创建。")


def credentials_error(username, password):
    if not 1 <= len(username.strip()) <= 60 or not 8 <= len(password) <= 256:
        return "账号名最多 60 字符，密码长度为 8–256 字符。"
    return None


def insert_account(username, password, role, *, staff_id=None, patient_id=None):
    insert_account_hash(
        username, generate_password_hash(password), role, staff_id=staff_id, patient_id=patient_id,
    )


def insert_account_hash(username, password_hash, role, *, staff_id=None, patient_id=None):
    with db.get_db().cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO sys_accounts (staff_id, patient_id, username, password_hash, role)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (staff_id, patient_id, username.strip(), password_hash, role),
        )
