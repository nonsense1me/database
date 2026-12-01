import os
import secrets

import mysql.connector
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from mysql.connector import errorcode

from . import db, records


def create_app():
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32),
        MYSQL={
            "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
            "port": int(os.environ.get("MYSQL_PORT", "3306")),
            "user": os.environ.get("MYSQL_USER", "hospital_app"),
            "password": os.environ.get("MYSQL_PASSWORD", ""),
            "database": os.environ.get("MYSQL_DATABASE", "hospital_registration"),
        },
    )
    app.teardown_appcontext(db.close_db)
    app.cli.add_command(db.init_db_command)
    app.register_blueprint(records.bp)

    @app.get("/")
    def index():
        return render_booking_page(request.args)

    @app.post("/registrations")
    def register():
        form = request.form
        expected_token = session.get("csrf_token")
        submitted_token = form.get("csrf_token", "")
        if not expected_token or not secrets.compare_digest(
            expected_token.encode("ascii"), submitted_token.encode("utf-8")
        ):
            abort(403, "挂号表单已失效，请刷新页面后重试。")

        patient_id = read_id(form, "patient_id")
        schedule_id = read_id(form, "schedule")
        if patient_id is None or schedule_id is None:
            return render_booking_page(form, error="请选择患者和排班。"), 400

        try:
            registration_id = db.create_registration(patient_id, schedule_id)
        except db.ScheduleUnavailable:
            return render_booking_page(form, error="该排班已约满、已过期或不存在，请重新选择。"), 409
        except mysql.connector.IntegrityError as error:
            if error.errno == errorcode.ER_DUP_ENTRY:
                return render_booking_page(form, error="该患者已经预约过这个排班。"), 409
            if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
                return render_booking_page(form, error="患者不存在，请重新选择。"), 400
            raise

        flash(f"挂号成功，挂号单号 {registration_id}。")
        return redirect(
            url_for(
                "index",
                department=read_id(form, "department"),
                doctor=read_id(form, "doctor"),
                schedule=schedule_id,
            ),
            code=303,
        )

    @app.errorhandler(mysql.connector.Error)
    def database_error(error):
        app.logger.error("MySQL operation failed", exc_info=error)
        return render_template("error.html", message="暂时无法访问挂号数据，请稍后重试。"), 503

    @app.errorhandler(403)
    def invalid_form(error):
        return render_template("error.html", message=error.description), 403

    return app


def read_id(values, name):
    value = values.get(name, type=int)
    if value is not None and 0 < value <= 4_294_967_295:
        return value
    return None


def render_booking_page(values, *, error=None):
    department_id = read_id(values, "department")
    doctor_id = read_id(values, "doctor")
    schedule_id = read_id(values, "schedule")
    departments = db.fetch_all("SELECT id, name FROM departments ORDER BY id")
    doctors = db.fetch_all(
        """
        SELECT id, name FROM doctors
        WHERE %s IS NULL OR department_id = %s
        ORDER BY name, id
        """,
        (department_id, department_id),
    )
    if not any(doctor["id"] == doctor_id for doctor in doctors):
        doctor_id = None

    schedules = db.list_schedules(department_id, doctor_id)
    selected_schedule = next((slot for slot in schedules if slot["id"] == schedule_id), None)
    patients = []
    if selected_schedule and selected_schedule["remaining_slots"] > 0:
        patients = db.fetch_all("SELECT id, name FROM patients ORDER BY id")
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe()
    return render_template(
        "index.html",
        departments=departments,
        doctors=doctors,
        department_id=department_id,
        doctor_id=doctor_id,
        schedules=schedules,
        selected_schedule=selected_schedule,
        patients=patients,
        selected_patient_id=read_id(values, "patient_id"),
        csrf_token=session["csrf_token"],
        error=error,
    )
