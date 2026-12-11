"""Transactional account operations for the patient and staff entry points."""

import hashlib
import re
import secrets

from werkzeug.security import check_password_hash, generate_password_hash

from .audit import write_audit
from .settings import rule


TOKEN_PATTERN = re.compile(r"([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{32})")
IDENTITY_ERROR = "身份核验失败，请核对信息或联系挂号窗口。"


def credentials_error(username, password):
    if not 1 <= len(username.strip()) <= 60 or not 8 <= len(password) <= 256:
        return "账号名最多 60 字符，密码长度为 8–256 字符。"
    return None


def insert_account(cursor, username, password, role, *, staff_id=None, patient_id=None):
    if password is not None and credentials_error(username, password):
        raise ValueError("账号凭据格式不正确。")
    password_hash = generate_password_hash(password) if password is not None else None
    return insert_account_hash(cursor, username, password_hash, role, staff_id=staff_id, patient_id=patient_id)


def open_pending_account(cursor, username, role, *, staff_id=None, patient_id=None):
    """Open an account and return (account_id, activation_code) in the caller's transaction."""
    account_id = insert_account(cursor, username, None, role, staff_id=staff_id, patient_id=patient_id)
    credential = issue_token(cursor, "activate", account_id=account_id)
    if credential is None:
        raise RuntimeError("无法为新账号签发激活码。")
    return account_id, credential


def insert_account_hash(cursor, username, password_hash, role, *, staff_id=None, patient_id=None):
    """Use an already computed password hash in a caller-owned transaction."""
    if not 1 <= len(username.strip()) <= 60:
        raise ValueError("账号凭据格式不正确。")
    cursor.execute(
        """
        INSERT INTO sys_accounts (staff_id, patient_id, username, password_hash, role, account_status)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (staff_id, patient_id, username.strip(), password_hash,
         role, "active" if password_hash is not None else "pending_activation"),
    )
    account_id = cursor.lastrowid
    write_audit(cursor, "account.open", "account", account_id, details={"role": role})
    return account_id


def lock_account(cursor, account_id):
    cursor.execute(
        "SELECT id, account_status, role, password_hash FROM sys_accounts WHERE id = %s FOR UPDATE",
        (account_id,),
    )
    return cursor.fetchone()


def patient_can_activate(cursor, patient_id):
    cursor.execute("SELECT id FROM patients WHERE id = %s AND verification_status = 'verified' FOR UPDATE", (patient_id,))
    if cursor.fetchone() is None:
        return False
    cursor.execute("SELECT id FROM sys_accounts WHERE patient_id = %s FOR UPDATE", (patient_id,))
    return cursor.fetchone() is None


def issue_token(cursor, kind, *, account_id=None, patient_id=None, invalidate_sessions=False):
    """Issue one credential after caller authorization or identity verification."""
    if kind not in ("activate", "reset") or (account_id is None) == (patient_id is None):
        raise ValueError("凭据类型或签发对象不正确。")
    if invalidate_sessions and account_id is None:
        raise ValueError("只有绑定账号的凭据可以使旧会话失效。")
    if account_id is not None:
        account = lock_account(cursor, account_id)
        required = "pending_activation" if kind == "activate" else "active"
        if not account or account["account_status"] != required:
            return None
        if invalidate_sessions:
            cursor.execute("UPDATE sys_accounts SET session_version = session_version + 1 WHERE id = %s", (account_id,))
        owner_column, owner_id = "account_id", account_id
    else:
        if kind != "activate" or not patient_can_activate(cursor, patient_id):
            return None
        owner_column, owner_id = "patient_id", patient_id

    cursor.execute(
        f"""
        UPDATE account_tokens SET revoked_at = UTC_TIMESTAMP(6)
        WHERE {owner_column} = %s AND kind = %s AND used_at IS NULL AND revoked_at IS NULL
        """,
        (owner_id, kind),
    )
    seconds = rule("token.activate_ttl_hours") * 3600 if kind == "activate" else rule("token.reset_ttl_mins") * 60
    selector, secret = secrets.token_urlsafe(16), secrets.token_urlsafe(24)
    cursor.execute(
        """
        INSERT INTO account_tokens (account_id, patient_id, kind, selector_digest, digest, expires_at)
        VALUES (%s, %s, %s, %s, %s, TIMESTAMPADD(SECOND, %s, UTC_TIMESTAMP(6)))
        """,
        (account_id, patient_id, kind, digest(selector), digest(secret), seconds),
    )
    write_audit(cursor, f"token.issue.{kind}", "account" if account_id is not None else "patient", owner_id)
    return f"{selector}.{secret}"


def reissue_account_credential(cursor, account_id, kind):
    """Replace an activation or reset code and invalidate sessions at issuance."""
    return issue_token(cursor, kind, account_id=account_id, invalidate_sessions=True)


def digest(secret):
    return hashlib.sha256(secret.encode("ascii")).digest()


def redeem_token(cursor, kind, credential, password, *, patient_id=None, username=None):
    """Return the account ID on success. Commit failed attempts when this returns None."""
    match = TOKEN_PATTERN.fullmatch(credential)
    if not match or kind not in ("activate", "reset"):
        return None
    selector, secret = match.groups()
    cursor.execute(
        "SELECT id, account_id, patient_id FROM account_tokens WHERE selector_digest = %s AND kind = %s",
        (digest(selector), kind),
    )
    owner = cursor.fetchone()
    if owner is None:
        return None
    token_id = owner["id"]
    account_id = owner["account_id"]
    # Lock the owner before touching the token, matching the issuance order.
    if account_id is not None:
        if patient_id is not None:
            return None
        account = lock_account(cursor, account_id)
        if not account or account["account_status"] != ("pending_activation" if kind == "activate" else "active"):
            return None
    elif patient_id is None or not patient_can_activate(cursor, owner["patient_id"]):
        return None

    cursor.execute(
        """
        SELECT digest, failed_attempts FROM account_tokens
        WHERE id = %s AND used_at IS NULL AND revoked_at IS NULL AND expires_at > UTC_TIMESTAMP(6)
        FOR UPDATE
        """,
        (token_id,),
    )
    token = cursor.fetchone()
    if token is None:
        return None
    if not secrets.compare_digest(bytes(token["digest"]), digest(secret)) or (
        account_id is None and patient_id != owner["patient_id"]
    ):
        attempts = token["failed_attempts"] + 1
        cursor.execute(
            """
            UPDATE account_tokens SET failed_attempts = %s,
                revoked_at = IF(%s >= %s, UTC_TIMESTAMP(6), NULL)
            WHERE id = %s
            """,
            (attempts, attempts, rule("token.max_failed_attempts"), token_id),
        )
        return None
    if credentials_error(username or ("account" if account_id is not None else ""), password):
        return None

    if account_id is None:
        account_id = insert_account(cursor, username, password, "patient", patient_id=patient_id)
        role = "patient"
    else:
        role = account["role"]
        set_password(cursor, account_id, password)
    cursor.execute("UPDATE account_tokens SET used_at = UTC_TIMESTAMP(6) WHERE id = %s", (token_id,))
    write_audit(cursor, f"token.redeem.{kind}", "account", account_id, actor=(account_id, role))
    return account_id


def set_password(cursor, account_id, password):
    cursor.execute(
        """
        UPDATE sys_accounts SET password_hash = %s, account_status = 'active',
            session_version = session_version + 1 WHERE id = %s
        """,
        (generate_password_hash(password), account_id),
    )


def change_password(cursor, account_id, current_password, new_password):
    account = lock_account(cursor, account_id)
    if (not account or account["account_status"] != "active" or
            credentials_error("account", new_password) or len(current_password) > 256 or
            not check_password_hash(account["password_hash"], current_password)):
        return False
    set_password(cursor, account_id, new_password)
    revoke_account_tokens(cursor, account_id)
    write_audit(cursor, "account.change_password", "account", account_id)
    return True


def disable_account(cursor, account_id):
    account = lock_account(cursor, account_id)
    if not account or account["account_status"] == "disabled":
        return False
    cursor.execute(
        "UPDATE sys_accounts SET account_status = 'disabled', session_version = session_version + 1 WHERE id = %s",
        (account_id,),
    )
    revoke_account_tokens(cursor, account_id)
    write_audit(cursor, "account.disable", "account", account_id)
    return True


def enable_account(cursor, account_id):
    """Resume a disabled account; an account without a password needs activation."""
    account = lock_account(cursor, account_id)
    if not account or account["account_status"] != "disabled":
        return False
    status = "active" if account["password_hash"] is not None else "pending_activation"
    cursor.execute(
        "UPDATE sys_accounts SET account_status = %s, session_version = session_version + 1 WHERE id = %s",
        (status, account_id),
    )
    write_audit(cursor, "account.enable", "account", account_id, details={"status": status})
    return True


def revoke_account_tokens(cursor, account_id):
    cursor.execute(
        """
        UPDATE account_tokens SET revoked_at = UTC_TIMESTAMP(6)
        WHERE account_id = %s AND used_at IS NULL AND revoked_at IS NULL
        """,
        (account_id,),
    )
