"""Interface tests for medical record entry (TC-REC-*)."""
import pytest

from helpers import (
    add_record,
    book,
    csrf_token,
    execute,
    record_url,
    row,
    scalar,
)

from hospital import db as database


def submit(doctor_client, registration_id, diagnosis="急性支气管炎", prescription="阿莫西林 0.5g 每日三次"):
    """Open the page first so the session carries a CSRF token, then submit."""
    doctor_client.get(record_url(registration_id))
    return doctor_client.post(
        record_url(registration_id),
        data={
            "csrf_token": csrf_token(doctor_client),
            "diagnosis": diagnosis,
            "prescription": prescription,
        },
    )


def test_create_record_success(doctor_client, seed):
    """TC-REC-01: a valid form stores the record and redirects to its page."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id)

    assert response.status_code == 303
    assert response.headers["Location"].endswith(record_url(registration_id))
    record = row(
        seed,
        "SELECT diagnosis, prescription, registration_id FROM medical_records WHERE registration_id = %s",
        (registration_id,),
    )
    assert record["diagnosis"] == "急性支气管炎"
    assert record["prescription"] == "阿莫西林 0.5g 每日三次"
    assert record["registration_id"] == registration_id

    page = doctor_client.get(record_url(registration_id))
    assert "病历录入成功" in page.text
    assert "急性支气管炎" in page.text


def test_create_record_marks_registration_completed(doctor_client, seed):
    """TC-REC-02: closing the visit moves registrations.status to completed."""
    registration_id = book(seed)
    assert scalar(seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,)) == "booked"

    submit(doctor_client, registration_id)

    assert (
        scalar(seed, "SELECT status FROM registrations WHERE id = %s", (registration_id,))
        == "completed"
    )


def test_duplicate_record_rejected(doctor_client, seed):
    """TC-REC-03: a second record for the same registration returns 409."""
    registration_id = book(seed)
    add_record(seed, registration_id)
    execute(seed, "UPDATE registrations SET status = 'completed' WHERE id = %s", (registration_id,))

    response = submit(doctor_client, registration_id)

    assert response.status_code == 409
    assert "已录入过病历" in response.text
    assert (
        scalar(
            seed,
            "SELECT COUNT(*) FROM medical_records WHERE registration_id = %s",
            (registration_id,),
        )
        == 1
    )


def test_empty_diagnosis_rejected(doctor_client, seed):
    """TC-REC-04: an empty diagnosis is rejected with a field message."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id, diagnosis="")

    assert response.status_code == 400
    assert "请填写诊断结果" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_empty_prescription_rejected(doctor_client, seed):
    """TC-REC-05: an empty prescription is rejected with a field message."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id, prescription="")

    assert response.status_code == 400
    assert "请填写处方" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_whitespace_only_rejected(doctor_client, seed):
    """TC-REC-06: whitespace-only input counts as empty for both fields."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id, diagnosis="   ", prescription="\n\t")

    assert response.status_code == 400
    assert "请填写诊断结果" in response.text
    assert "请填写处方" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_too_long_diagnosis_rejected(doctor_client, seed):
    """TC-REC-07: one character past the limit is rejected."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id, diagnosis="诊" * 2001)

    assert response.status_code == 400
    assert "不能超过 2000 字" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_max_length_accepted(doctor_client, seed):
    """TC-REC-08: exactly 2000 characters is accepted."""
    registration_id = book(seed)

    response = submit(doctor_client, registration_id, diagnosis="诊" * 2000, prescription="药" * 2000)

    assert response.status_code == 303
    assert (
        scalar(
            seed,
            "SELECT CHAR_LENGTH(diagnosis) FROM medical_records WHERE registration_id = %s",
            (registration_id,),
        )
        == 2000
    )


def test_values_are_stripped(doctor_client, seed):
    """TC-REC-09: surrounding whitespace is removed before storing."""
    registration_id = book(seed)

    submit(doctor_client, registration_id, diagnosis="  复诊  ", prescription="  多喝水  ")

    record = row(
        seed,
        "SELECT diagnosis, prescription FROM medical_records WHERE registration_id = %s",
        (registration_id,),
    )
    assert record["diagnosis"] == "复诊"
    assert record["prescription"] == "多喝水"


def test_multiline_prescription_preserved(doctor_client, seed):
    """TC-REC-10: line breaks inside the prescription survive the round trip."""
    registration_id = book(seed)

    submit(doctor_client, registration_id, prescription="第一行：阿莫西林\n第二行：多喝水")

    page = doctor_client.get(record_url(registration_id))
    assert "第一行：阿莫西林\n第二行：多喝水" in page.text


def test_html_is_escaped(doctor_client, seed):
    """TC-REC-11: user text is escaped, never rendered as markup."""
    registration_id = book(seed)

    submit(doctor_client, registration_id, diagnosis="<script>alert(1)</script>")

    page = doctor_client.get(record_url(registration_id))
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text


def test_missing_csrf_rejected(doctor_client, seed):
    """TC-REC-12: a submission without a CSRF token is refused."""
    registration_id = book(seed)

    response = doctor_client.post(
        record_url(registration_id),
        data={"diagnosis": "诊断", "prescription": "处方"},
    )

    assert response.status_code == 403
    assert "表单已失效" in response.text
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_wrong_csrf_rejected(doctor_client, seed):
    """TC-REC-13: a mismatched CSRF token is refused."""
    registration_id = book(seed)
    doctor_client.get(record_url(registration_id))

    response = doctor_client.post(
        record_url(registration_id),
        data={"csrf_token": "not-the-real-token", "diagnosis": "诊断", "prescription": "处方"},
    )

    assert response.status_code == 403
    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0


def test_unknown_registration_returns_404(doctor_client, seed):
    """TC-REC-14: an unknown registration id shows the module error page."""
    response = doctor_client.get(record_url(999999))

    assert response.status_code == 404
    assert "挂号单不存在" in response.text


@pytest.mark.parametrize("registration_id", ["0", "-1", "abc", "4294967296"])
def test_invalid_registration_id_returns_404(doctor_client, seed, registration_id):
    """TC-REC-15: out-of-range and non-numeric ids never reach the app as an id."""
    response = doctor_client.get("/registrations/{}/record".format(registration_id))

    assert response.status_code == 404


def test_create_record_rolls_back_on_missing_registration(app, seed):
    """TC-REC-16: a failed insert leaves nothing behind."""
    with app.app_context():
        with pytest.raises(database.RegistrationNotFound):
            database.create_medical_record(999999, "诊断", "处方", doctor_id=1)

    assert scalar(seed, "SELECT COUNT(*) FROM medical_records") == 0
