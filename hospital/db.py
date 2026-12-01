from pathlib import Path

import click
import mysql.connector
from flask import current_app, g
from flask.cli import with_appcontext


SQL_DIRECTORY = Path(__file__).resolve().parent.parent / "sql"


class ScheduleUnavailable(Exception):
    """The selected schedule has no bookable slots."""


def get_db():
    if "db" not in g:
        g.db = mysql.connector.connect(
            **current_app.config["MYSQL"],
            charset="utf8mb4",
            autocommit=True,
            connection_timeout=5,
        )
    return g.db


def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def fetch_all(sql, parameters=()):
    with get_db().cursor(dictionary=True) as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchall()


def list_schedules(department_id, doctor_id):
    return fetch_all(
        """
        SELECT s.id, s.visit_date, s.remaining_slots,
               d.name AS doctor_name, d.title, dept.name AS department_name
        FROM schedules AS s
        JOIN doctors AS d ON d.id = s.doctor_id
        JOIN departments AS dept ON dept.id = d.department_id
        WHERE s.visit_date >= CURRENT_DATE
          AND (%s IS NULL OR dept.id = %s)
          AND (%s IS NULL OR d.id = %s)
        ORDER BY s.visit_date, dept.id, d.id, s.id
        """,
        (department_id, department_id, doctor_id, doctor_id),
    )


def create_registration(patient_id, schedule_id):
    connection = get_db()
    connection.start_transaction()
    try:
        with connection.cursor() as cursor:
            # InnoDB locks the schedule row and checks availability for each writer.
            cursor.execute(
                """
                UPDATE schedules
                SET remaining_slots = remaining_slots - 1
                WHERE id = %s AND remaining_slots > 0 AND visit_date >= CURRENT_DATE
                """,
                (schedule_id,),
            )
            if cursor.rowcount != 1:
                raise ScheduleUnavailable

            cursor.execute(
                "INSERT INTO registrations (patient_id, schedule_id) VALUES (%s, %s)",
                (patient_id, schedule_id),
            )
            registration_id = cursor.lastrowid
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return registration_id


@click.command("init-db")
@click.option("--seed", is_flag=True, help="Load the course demo data.")
@with_appcontext
def init_db_command(seed):
    scripts = ["schema.sql", "seed.sql"] if seed else ["schema.sql"]
    try:
        connection = get_db()
        for script in scripts:
            with connection.cursor() as cursor:
                cursor.execute((SQL_DIRECTORY / script).read_text(encoding="utf-8"))
                while cursor.nextset():
                    pass
    except mysql.connector.Error as error:
        if "db" in g:
            g.db.rollback()
        raise click.ClickException(str(error)) from error
    click.echo("Database tables and demo data are ready." if seed else "Database tables are ready.")
