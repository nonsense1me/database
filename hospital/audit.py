"""Append audit evidence inside the transaction that changes business data."""

import json

from flask import g, has_request_context


def write_audit(cursor, action, target_type, target_id, *, reason=None, details=None, actor=None):
    """Store actor and non-sensitive metadata. Never pass credentials or record text."""
    if actor is None and has_request_context():
        account = g.get("account")
        if account is not None:
            actor = (account["id"], account["role"])
    actor_id, actor_role = actor or (None, "system")
    cursor.execute(
        """
        INSERT INTO audit_logs (actor_account_id, actor_role, action, target_type, target_id, reason, details)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (actor_id, actor_role, action, target_type, target_id, reason,
         json.dumps(details, ensure_ascii=False) if details is not None else None),
    )
