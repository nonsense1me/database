"""Role-specific logins and access checks for patients and staff."""

from functools import wraps

import click
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from flask.cli import with_appcontext
from mysql.connector import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import db
from .account_lifecycle import disable_account as disable_account
from .account_lifecycle import enable_account as enable_account
from .account_lifecycle import credentials_error, insert_account as insert_account_row
from .account_lifecycle import open_pending_account as open_pending_account
from .account_lifecycle import redeem_token
from .account_lifecycle import reissue_account_credential as reissue_account_credential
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
               p.id AS patient_id, d.id AS doctor_id, st.id AS staff_id, st.status AS staff_status,
               d.can_schedule, d.can_sign_record, a.session_version
        FROM sys_accounts AS a
        LEFT JOIN patients AS p ON p.id = a.patient_id
        LEFT JOIN staff AS st ON st.id = a.staff_id
        LEFT JOIN doctors AS d ON d.staff_id = st.id
        WHERE {clause} = %s AND a.account_status = 'active' AND (
            (a.role = 'patient' AND p.id IS NOT NULL)
            OR (a.role IN ('admin', 'registrar') AND st.status = 'active')
            OR (a.role = 'doctor' AND d.id IS NOT NULL AND st.staff_category = 'doctor'
                AND st.status IN ('active', 'on_leave'))
        )
        """,
        (value,),
    )


@bp.before_app_request
def load_account():
    account_id = session.get("account_id")
    g.account = None
    if account_id is not None:
        version = session.get("session_version")
        account = account_query("a.id", account_id) if version is not None else None
        if account is None or account["session_version"] != version:
            session.clear()
        else:
            g.account = account


@bp.after_app_request
def protect_account_pages(response):
    if g.get("account") is not None or request.endpoint in {
            "auth.login", "auth.logout", "auth.activate", "auth.reset_password"}:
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
            session.update(account_id=account["id"], session_version=account["session_version"])
            return redirect(url_for(ROLE_HOME[account["role"]]), code=303)
        return render_template("login.html", role=role, error="无法使用此账号登录所选入口，请核对身份、账号和密码。"), 401
    return render_template("login.html", role=role)


@bp.route("/activate", defaults={"kind": "activate"}, endpoint="activate", methods=["GET", "POST"])
@bp.route("/reset-password", defaults={"kind": "reset"}, endpoint="reset_password", methods=["GET", "POST"])
def set_password_with_credential(kind):
    if request.method == "GET":
        return render_template("account_credential.html", kind=kind)
    require_csrf("表单已失效，请刷新页面后重试。")
    password = request.form.get("password", "")
    if not 8 <= len(password) <= 256 or password != request.form.get("password_confirmation"):
        return render_template(
            "account_credential.html", kind=kind, error="请输入 8–256 字符的密码，并确认两次输入一致。",
        ), 400

    credential = request.form.get("credential", "").strip()
    with db.transaction() as cursor:
        account_id = redeem_token(cursor, kind, credential, password)
    if account_id is None:
        return render_template(
            "account_credential.html", kind=kind, error="凭据无效或已失效。请核对后重试，或联系签发人员。",
        ), 400

    session.clear()
    flash("密码已设置，请登录。")
    return redirect(url_for("auth.login"), code=303)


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
          AND (%s <> 'doctor' OR (d.id IS NOT NULL AND st.staff_category = 'doctor'))
        """,
        (staff_no, role),
    )
    if staff is None:
        raise click.ClickException("职工不存在、当前不在职，或缺少对应的医生档案。")
    try:
        insert_account(username, password, role, staff_id=staff["id"])
    except IntegrityError as error:
        raise click.ClickException("用户名已存在或该职工已有账号。") from error
    click.echo("账号已创建。")


def insert_account(username, password, role, *, staff_id=None, patient_id=None):
    """Compatibility entry point for existing account creation pages and CLI."""
    with db.transaction() as cursor:
        return insert_account_row(cursor, username, password, role, staff_id=staff_id, patient_id=patient_id)
