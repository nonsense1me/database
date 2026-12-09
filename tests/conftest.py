"""Fixtures for the medical record test suite.

Integration tests need a MySQL server. They always use a dedicated schema
(``hospital_registration_test`` by default) so the demo data in
``hospital_registration`` is never modified.

The test account needs these privileges on the test schema, on top of the ones the
application itself uses:

    GRANT CREATE, DELETE, DROP, ALTER ON hospital_registration_test.* TO 'hospital_app'@'127.0.0.1';

Connection settings come from MYSQL_HOST, MYSQL_PORT, MYSQL_USER and
MYSQL_PASSWORD, matching the application defaults. Set TEST_MYSQL_DATABASE to use
another test schema name.
"""
import datetime as dt

import mysql.connector
import pytest

from helpers import (
    TEST_DATABASE,
    clear,
    connect,
    connection_settings,
    seed_base_data,
    use_account,
)

from hospital import create_app
from hospital.migration import prepare_database


@pytest.fixture(scope="session")
def database_schema():
    """Create the test schema once and make sure the tables exist."""
    settings = connection_settings()
    label = "{user}@{host}:{port}/{db}".format(db=TEST_DATABASE, **settings)
    try:
        server = mysql.connector.connect(**settings, connection_timeout=5)
    except mysql.connector.Error as error:
        pytest.skip("无法连接 MySQL（{}）：{}".format(label, error))
    try:
        with server.cursor() as cursor:
            cursor.execute(
                "CREATE DATABASE IF NOT EXISTS {} CHARACTER SET utf8mb4".format(TEST_DATABASE)
            )
    except mysql.connector.Error:
        # The schema may already exist and the account may not hold CREATE; the
        # connection below reports the real problem if it is missing.
        pass
    finally:
        server.close()

    conn = connect()
    try:
        prepare_database(conn)
    finally:
        conn.close()
    return TEST_DATABASE


@pytest.fixture()
def db_conn(database_schema):
    """Autocommit connection used to arrange data and assert database state."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture()
def seed(database_schema, db_conn):
    """Reset every table and insert the fixed reference data.

    Schedules always lie in the future so the booking flow accepts them:
      1: tomorrow, 3 slots, doctor 1 (全科医学科)
      2: tomorrow+1, 1 slot, doctor 1
      3: tomorrow+1, 4 slots, doctor 2 (全科医学科)
      4: tomorrow+2, 2 slots, doctor 3 (骨科)
      5: tomorrow+2, 0 slots, doctor 4 (眼科, 已约满)
    """
    today = dt.date.today()
    clear(db_conn)
    seed_base_data(
        db_conn,
        [
            (1, today + dt.timedelta(days=1), 3, 1),
            (2, today + dt.timedelta(days=2), 1, 1),
            (3, today + dt.timedelta(days=2), 4, 2),
            (4, today + dt.timedelta(days=3), 2, 3),
            (5, today + dt.timedelta(days=3), 0, 4),
        ],
    )
    return db_conn


@pytest.fixture()
def app(seed, monkeypatch):
    settings = connection_settings()
    monkeypatch.setenv("MYSQL_HOST", settings["host"])
    monkeypatch.setenv("MYSQL_PORT", str(settings["port"]))
    monkeypatch.setenv("MYSQL_USER", settings["user"])
    monkeypatch.setenv("MYSQL_PASSWORD", settings["password"])
    monkeypatch.setenv("MYSQL_DATABASE", TEST_DATABASE)
    monkeypatch.setenv("FLASK_SECRET_KEY", "medical-record-test-secret")
    application = create_app()
    application.config.update(TESTING=True)
    return application


@pytest.fixture()
def client(app):
    return use_account(app.test_client(), "registrar")


@pytest.fixture()
def admin_client(app):
    return use_account(app.test_client(), "admin")


@pytest.fixture()
def doctor_client(app):
    return use_account(app.test_client(), "doctor")
