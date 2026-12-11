"""Shared booking rules and status values for the four workbenches."""

from flask import current_app


REGISTRATION_STATUSES = {
    "booked": "已挂号",
    "checked_in": "已签到",
    "in_consultation": "接诊中",
    "completed": "已就诊",
    "cancelled": "已取消",
    "no_show": "未到诊",
    "missed": "已过号",
}
DEFAULTS = {
    "booking.advance_days": 7,
    "booking.max_same_dept_per_day": 1,
    "booking.max_same_slot_per_day": 2,
    "booking.max_unverified_active": 1,
    "cancel.online_cutoff_hours": 24,
    "cancel.max_voluntary_in_7d": 3,
    "checkin.open_before_mins": 30,
    "checkin.close_before_end_mins": 15,
    "noshow.grace_mins": 30,
    "noshow.window_days": 90,
    "noshow.threshold_count": 3,
    "noshow.ban_days": 30,
    "token.activate_ttl_hours": 24,
    "token.reset_ttl_mins": 15,
    "token.max_failed_attempts": 5,
}


def rule(key):
    return current_app.config["HOSPITAL_RULES"].get(key, DEFAULTS[key])
