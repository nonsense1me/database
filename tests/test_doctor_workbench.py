"""Doctor workbench and record lifecycle tests (v2.0 Q2–Q5, A7/A9)."""
import pytest

from helpers import book, csrf_token, execute, record_url, row, scalar

from hospital import db as database


def checked_in(conn, registration_id, queue_no=1, patient_id=1, schedule_id=1):
    execute(
        conn,
        """
        UPDATE registrations
           SET status = 'checked_in', queue_no = %s, checked_in_at = NOW(),
               patient_id = %s, schedule_id = %s
         WHERE id = %s
        """,
        (queue_no, patient_id, schedule_id, registration_id),
    )


def submit(client, registration_id, **data):
    client.get(record_url(registration_id))
    payload = {"csrf_token": csrf_token(client)}
    payload.update(data)
    return client.post(record_url(registration_id), data=payload)


def test_queue_only_shows_own_checked_in_patients(doctor_client, seed):
    """Q2: a doctor must not see another doctor's waiting patients."""
    mine = book(seed, patient_id=1, schedule_id=1, status="checked_in")
    theirs = book(seed, patient_id=2, schedule_id=3, status="checked_in")
    execute(seed, "UPDATE registrations SET queue_no = 1 WHERE id = %s", (mine,))
    execute(seed, "UPDATE registrations SET queue_no = 2 WHERE id = %s", (theirs,))

    page = doctor_client.get("/records")

    assert page.status_code == 200
    assert "测试患者甲" in page.text
    assert "测试患者乙" not in page.text


def test_start_consultation_only_succeeds_once(app, seed):
    """Q2: two concurrent starts leave a single valid consultation."""
    registration_id = book(seed, status="checked_in")
    execute(seed, "UPDATE registrations SET queue_no = 1 WHERE id = %s", (registration_id,))

    with app.app_context():
        assert database.start_consultation(registration_id, doctor_id=1) is True
        with pytest.raises(database.InvalidTransition):
            database.start_consultation(registration_id, doctor_id=1)


def test_return_to_queue_clears_consultation(app, seed):
    """Q2: before confirmation a doctor can hand the patient back to the queue."""
    registration_id = book(seed, status="checked_in")
    execute(seed, "UPDATE registrations SET queue_no = 1 WHERE id = %s", (registration_id,))

    with app.app_context():
        database.start_consultation(registration_id, doctor_id=1)
        assert database.return_to_queue(registration_id, doctor_id=1) is True

    state = row(
        seed,
        "SELECT status, consult_started_at, confirm_doctor_id FROM registrations WHERE id = %s",
        (registration_id,),
    )
    assert state["status"] == "checked_in"
    assert state["consult_started_at"] is None
    assert state["confirm_doctor_id"] is None


def test_draft_then_confirm_keeps_registration_open_until_confirmed(app, doctor_client, seed):
    """Q3: drafts are private and only confirmation closes the registration."""
    registration_id = book(seed, status="checked_in")
    execute(seed, "UPDATE registrations SET queue_no = 1 WHERE id = %s", (registration_id,))
    with app.app_context():
        database.start_consultation(registration_id, doctor_id=1)

    response = submit(
        doctor_client, registration_id, action="save_draft",
        diagnosis="草稿诊断", prescription="草稿处方",
    )
    assert response.status_code == 303
    assert scalar(
        seed, "SELECT status FROM medical_records WHERE registration_id = %s", (registration_id,)
    ) == "draft"
    assert scalar(
        seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,)
    ) == "checked_in"

    response = submit(
        doctor_client, registration_id, action="confirm",
        diagnosis="草稿诊断", prescription="草稿处方",
    )
    assert response.status_code == 303
    assert scalar(
        seed, "SELECT status FROM medical_records WHERE registration_id = %s", (registration_id,)
    ) == "confirmed"
    assert scalar(
        seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,)
    ) == "completed"


def test_patient_query_hides_drafts(app, seed):
    """Q3/A7: a patient can never read a draft through the portal query."""
    registration_id = book(seed)
    with app.app_context():
        database.save_medical_record_draft(
            registration_id, "私密草稿", "私密处方", doctor_id=1
        )
        assert database.get_medical_record(registration_id)["record_status"] == "draft"
        assert database.get_medical_record(registration_id, confirmed_only=True) is None


def test_revision_keeps_immutable_snapshot_and_bumps_version(app, seed):
    """Q4: revising stores the previous confirmed text with a reason."""
    registration_id = book(seed)
    with app.app_context():
        record_id = database.create_medical_record(
            registration_id, "原诊断", "原处方", doctor_id=1
        )
        version = database.revise_medical_record(
            record_id, "新诊断", "新处方", "复查结果更新", doctor_id=1
        )
        revisions = database.list_record_revisions(record_id)

    assert version == 2
    record = row(seed, "SELECT diagnosis, version FROM medical_records WHERE id = %s", (record_id,))
    assert record["diagnosis"] == "新诊断"
    assert record["version"] == 2
    assert len(revisions) == 1
    assert revisions[0]["version"] == 1
    assert revisions[0]["diagnosis"] == "原诊断"
    assert revisions[0]["reason"] == "复查结果更新"


def test_revision_requires_reason(app, seed):
    with app.app_context():
        registration_id = book(seed)
        record_id = database.create_medical_record(
            registration_id, "原诊断", "原处方", doctor_id=1
        )
        with pytest.raises(database.RevisionReasonRequired):
            database.revise_medical_record(
                record_id, "新诊断", "新处方", "  ", doctor_id=1
            )


def test_signing_right_can_be_revoked(doctor_client, seed):
    """Q1: can_sign_record = 0 blocks entry even for an active doctor."""
    registration_id = book(seed)
    execute(seed, "UPDATE doctors SET can_sign_record = 0 WHERE id = 1")

    response = submit(
        doctor_client, registration_id,
        diagnosis="不应写入", prescription="不应写入",
    )

    assert response.status_code == 403
    assert scalar(
        seed, "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s", (registration_id,)
    ) == 0


def test_cross_doctor_record_access_is_denied(doctor_client, seed):
    """A9: a doctor cannot open a registration on another doctor's schedule."""
    registration_id = book(seed, patient_id=2, schedule_id=3)
    assert doctor_client.get(record_url(registration_id)).status_code == 404
