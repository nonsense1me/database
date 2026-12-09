"""One registration keeps at most one medical record (TC-ONE-*)."""
import threading

import mysql.connector
import pytest
from mysql.connector import errorcode

from helpers import add_record, book, record_url, scalar, use_account

from hospital import db as database


def test_unique_constraint_blocks_second_record(seed):
    """TC-ONE-01: the database unique key rejects a second row."""
    registration_id = book(seed)
    add_record(seed, registration_id)

    with pytest.raises(mysql.connector.IntegrityError) as caught:
        add_record(seed, registration_id, diagnosis="第二份诊断")

    assert caught.value.errno == errorcode.ER_DUP_ENTRY
    assert (
        scalar(
            seed,
            "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s",
            (registration_id,),
        )
        == 1
    )


def test_concurrent_submissions_keep_single_record(app, seed):
    """TC-ONE-02: two simultaneous submissions keep exactly one record."""
    registration_id = book(seed)
    barrier = threading.Barrier(2)
    statuses = []
    errors = []

    def submit(index):
        try:
            client = use_account(app.test_client(), "doctor")
            client.get(record_url(registration_id))
            with client.session_transaction() as session:
                token = session.get("csrf_token", "")
            barrier.wait(timeout=10)
            response = client.post(
                record_url(registration_id),
                data={
                    "csrf_token": token,
                    "diagnosis": "并发诊断{}".format(index),
                    "prescription": "并发处方{}".format(index),
                },
            )
            statuses.append(response.status_code)
        except Exception as error:  # pragma: no cover - surfaced in the assertion below
            errors.append(error)

    threads = [threading.Thread(target=submit, args=(index,)) for index in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert sorted(statuses) == [303, 409]
    assert (
        scalar(
            seed,
            "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s",
            (registration_id,),
        )
        == 1
    )


def test_data_layer_duplicate_detected(app, seed):
    """TC-ONE-03: the data layer reports a duplicate before the unique key does."""
    registration_id = book(seed)

    with app.app_context():
        database.create_medical_record(registration_id, "首诊诊断", "首诊处方", doctor_id=1)
        with pytest.raises(database.DuplicateMedicalRecord):
            database.create_medical_record(registration_id, "重复诊断", "重复处方", doctor_id=1)

    assert (
        scalar(
            seed,
            "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s",
            (registration_id,),
        )
        == 1
    )
