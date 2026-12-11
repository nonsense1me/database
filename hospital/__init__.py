import json
import os
import secrets

import mysql.connector
from flask import Flask, abort, flash, g, redirect, render_template, request, url_for
from mysql.connector import errorcode

from . import auth, db, portal, records, registrations, schedules, staff
from .catalog import bp as catalog_blueprint
from .forms import booking_context, csrf_token, read_id, require_csrf
from .patients import patient_admin, patient_onboarding, patients_blueprint


def create_app():
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32),
        HOSPITAL_RULES=json.loads(os.environ.get("FLASK_HOSPITAL_RULES", "{}")),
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
    app.cli.add_command(db.settle_no_show_command)
    app.cli.add_command(auth.create_account)
    app.register_blueprint(auth.bp)
    app.register_blueprint(portal.bp)
    app.register_blueprint(registrations.bp)
    app.register_blueprint(staff.bp)
    app.jinja_env.globals.update(
        form_csrf_token=csrf_token, time_slot_labels=schedules.TIME_SLOTS,
        role_labels=auth.ROLE_LABELS, role_home=auth.ROLE_HOME,
    )
    app.register_blueprint(patients_blueprint)
    app.register_blueprint(patient_onboarding)
    app.register_blueprint(patient_admin)
    app.register_blueprint(records.bp)
    app.register_blueprint(schedules.bp)
    app.register_blueprint(catalog_blueprint)

    @app.get("/")
    def landing():
        return render_template("landing.html")

    @app.get("/booking")
    @auth.roles_required("registrar")
    def index():
        return render_booking_page(request.args)

    @app.get("/patient/booking")
    @auth.roles_required("patient")
    def patient_booking():
        return render_booking_page(request.args)

    @app.post("/registrations")
    @auth.roles_required("registrar", "patient")
    def register():
        require_csrf("挂号表单已失效，请刷新页面后重试。")
        form = request.form

        patient_id = read_id(form, "patient_id")
        patient_view = g.account["role"] == "patient"
        if patient_view:
            own_id = g.account["patient_id"]
            if "patient_id" in form and patient_id != own_id:
                abort(403, "患者账号只能为本人挂号。")
            patient_id = own_id
        selection = booking_context(form)
        schedule_id = selection["schedule"]
        if patient_id is None or schedule_id is None:
            return render_booking_page(form, error="请选择患者和排班。"), 400

        try:
            registration_id = db.create_registration(patient_id, schedule_id, online=patient_view)
        except db.PatientBookingFrozen as error:
            until = error.args[0].strftime("%Y-%m-%d %H:%M")
            return render_booking_page(form, error=f"线上预约已冻结至 {until}，可联系挂号窗口。"), 409
        except db.UnverifiedPatientLimit:
            return render_booking_page(form, error="待核验患者最多保留一笔未就诊预约，请到挂号窗口核验。"), 409
        except db.ScheduleUnavailable:
            return render_booking_page(form, error="该排班已约满、已过期或不存在，请重新选择。"), 409
        except db.BookingWindowClosed as error:
            return render_booking_page(form, error=str(error)), 409
        except db.BookingLimitExceeded as error:
            return render_booking_page(form, error=error.message), 429
        except db.InvalidTransition as error:
            return render_booking_page(form, error=error.message), 409
        except mysql.connector.IntegrityError as error:
            if error.errno == errorcode.ER_DUP_ENTRY:
                return render_booking_page(form, error="该患者已经预约过这个排班。"), 409
            if error.errno in (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2):
                return render_booking_page(form, error="患者不存在，请重新选择。"), 400
            raise

        flash(f"挂号成功，挂号单号 {registration_id}。")
        if patient_view:
            return redirect(url_for("portal.registrations"), code=303)
        return redirect(url_for("index", patient_id=patient_id, **selection), code=303)

    @app.errorhandler(mysql.connector.Error)
    def database_error(error):
        app.logger.error("MySQL operation failed", exc_info=error)
        return render_template("error.html", message="暂时无法访问挂号数据，请稍后重试。"), 503

    @app.errorhandler(403)
    def invalid_form(error):
        return render_template("error.html", message=error.description), 403

    return app


def render_booking_page(values, *, error=None):
    department_id = read_id(values, "department")
    doctor_id = read_id(values, "doctor")
    schedule_id = read_id(values, "schedule")
    departments = db.fetch_all("SELECT id, name FROM departments WHERE status = 'active' ORDER BY id")
    doctors = db.list_schedule_doctors(department_id)
    if not any(doctor["id"] == doctor_id for doctor in doctors):
        doctor_id = None

    schedules = db.list_schedules(department_id, doctor_id)
    selected_schedule = next((slot for slot in schedules if slot["id"] == schedule_id), None)
    patient_view = g.account["role"] == "patient"
    selected_patient_id = read_id(values, "patient_id")
    needs_verification = False
    pending_activation = None
    if patient_view:
        patient = db.get_patient(g.account["patient_id"])
        needs_verification = bool(patient and patient["verification_status"] == "online_unverified")
    patients = []
    if not patient_view and selected_schedule and selected_schedule["remaining_slots"] > 0:
        patients = db.fetch_all("SELECT id, name FROM patients ORDER BY id")
    if not patient_view and selected_patient_id:
        selected_patient = db.get_patient(selected_patient_id)
        if selected_patient and not selected_patient["has_account"]:
            pending_activation = selected_patient["id"]
    return render_template(
        "index.html",
        departments=departments,
        doctors=doctors,
        department_id=department_id,
        doctor_id=doctor_id,
        schedules=schedules,
        selected_schedule=selected_schedule,
        patients=patients,
        patient_view=patient_view,
        needs_verification=needs_verification,
        booking_endpoint="patient_booking" if patient_view else "index",
        selected_patient_id=selected_patient_id,
        pending_activation=pending_activation,
        csrf_token=csrf_token(),
        error=error,
    )
