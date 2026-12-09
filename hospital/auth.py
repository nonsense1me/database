"""Staff sessions and role-based access checks."""

from functools import wraps

import click
from flask import Blueprint, abort, g, redirect, render_template, request, session, url_for
from flask.cli import with_appcontext
from mysql.connector import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import db
from .forms import csrf_token, require_csrf


bp = Blueprint("auth", __name__)
ROLE_HOME = {
    "admin": "schedules.directory",
    "registrar": "index",
    "doctor": "records.list_records",
}
DUMMY_HASH = generate_password_hash("invalid-credentials")


def account_query(clause, value):
    return db.fetch_one(
        f"""
        SELECT a.id, a.username, a.password_hash, a.role, st.name, d.id AS doctor_id
        FROM sys_accounts AS a
        JOIN staff AS st ON st.id = a.staff_id
        LEFT JOIN doctors AS d ON d.staff_id = st.id
        WHERE {clause} = %s AND st.status = 'active'
          AND (a.role <> 'doctor' OR (d.id IS NOT NULL AND {db.ACTIVE_DOCTOR}))
        """,
        (value,),
    )


@bp.before_app_request
def load_account():
    account_id = session.get("account_id")
    g.account = account_query("a.id", account_id) if account_id is not None else None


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
def login():
    if g.account is not None:
        return redirect(url_for(ROLE_HOME[g.account["role"]]), code=303)
    if request.method == "POST":
        require_csrf("登录表单已失效，请刷新页面后重试。")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        account = account_query("a.username", username) if 0 < len(username) <= 60 else None
        password_hash = account["password_hash"] if account else DUMMY_HASH
        if len(password) <= 256 and check_password_hash(password_hash, password) and account:
            session.clear()
            session["account_id"] = account["id"]
            return redirect(url_for(ROLE_HOME[account["role"]]), code=303)
        return render_template("login.html", error="账号或密码无效，或账号已停用。"), 401
    return render_template("login.html")


@bp.post("/logout")
def logout():
    require_csrf("退出表单已失效，请刷新页面后重试。")
    session.clear()
    return redirect(url_for("auth.login"), code=303)


@click.command("create-account")
@click.argument("staff_no")
@click.argument("username")
@click.argument("role", type=click.Choice(ROLE_HOME))
@click.password_option(confirmation_prompt=True)
@with_appcontext
def create_account(staff_no, username, role, password):
    """Create a login linked to an existing staff number."""
    if not 1 <= len(username.strip()) <= 60 or not 8 <= len(password) <= 256:
        raise click.ClickException("账号名最多 60 字符，密码长度为 8–256 字符。")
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
        with db.get_db().cursor() as cursor:
            cursor.execute(
                "INSERT INTO sys_accounts (staff_id, username, password_hash, role) VALUES (%s, %s, %s, %s)",
                (staff["id"], username.strip(), generate_password_hash(password), role),
            )
    except IntegrityError as error:
        raise click.ClickException("用户名已存在或该职工已有账号。") from error
    click.echo("账号已创建。")
