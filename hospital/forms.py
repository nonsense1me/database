from decimal import Decimal
import re
import secrets

from flask import abort, request, session


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe()
    return session["csrf_token"]


def require_csrf(expired_message):
    expected = session.get("csrf_token")
    submitted = request.form.get("csrf_token", "")
    if not expected or not secrets.compare_digest(expected.encode("ascii"), submitted.encode("utf-8")):
        abort(403, expired_message)


def read_id(values, name):
    value = values.get(name, type=int)
    if value is not None and 0 < value <= 4_294_967_295:
        return value
    return None


def read_fee(form):
    value = form.get("registration_fee", "").strip() or "0.00"
    if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", value):
        return Decimal(value)
    return None


def booking_context(values):
    return {name: read_id(values, name) for name in ("department", "doctor", "schedule")}
