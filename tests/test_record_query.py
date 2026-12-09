"""Interface tests for the medical record query page (TC-QRY-*)."""
from helpers import add_patient, add_record, book, scalar


def test_query_by_registration_id(doctor_client, seed):
    """TC-QRY-01: filtering by registration id returns only that record."""
    first = book(seed, patient_id=1, schedule_id=1)
    second = book(seed, patient_id=2, schedule_id=2)
    add_record(seed, first, diagnosis="肺炎诊断", prescription="肺炎处方")
    add_record(seed, second, diagnosis="骨折诊断", prescription="骨折处方")

    page = doctor_client.get("/records", query_string={"registration": first})

    assert page.status_code == 200
    assert "肺炎诊断" in page.text
    assert "骨折诊断" not in page.text


def test_query_by_patient_name(doctor_client, seed):
    """TC-QRY-02: patient names match on a substring."""
    first = book(seed, patient_id=1, schedule_id=1)
    second = book(seed, patient_id=2, schedule_id=2)
    add_record(seed, first, diagnosis="甲患者诊断", prescription="处方甲")
    add_record(seed, second, diagnosis="乙患者诊断", prescription="处方乙")

    page = doctor_client.get("/records", query_string={"patient": "患者甲"})

    assert page.status_code == 200
    assert "甲患者诊断" in page.text
    assert "乙患者诊断" not in page.text


def test_query_combines_filters(doctor_client, seed):
    """TC-QRY-03: registration id and patient name are combined with AND."""
    first = book(seed, patient_id=1, schedule_id=1)
    add_record(seed, first, diagnosis="甲患者诊断")

    page = doctor_client.get("/records", query_string={"registration": first, "patient": "患者乙"})

    assert page.status_code == 200
    assert "没有符合条件的病历" in page.text


def test_query_without_match_shows_empty_state(doctor_client, seed):
    """TC-QRY-04: an empty result renders the placeholder, not an error."""
    registration_id = book(seed, patient_id=1, schedule_id=1)
    add_record(seed, registration_id)

    page = doctor_client.get("/records", query_string={"patient": "查无此人"})

    assert page.status_code == 200
    assert "没有符合条件的病历" in page.text


def test_query_escapes_wildcards(doctor_client, seed):
    """TC-QRY-05: '%' in the search box matches a literal percent sign."""
    wildcard_patient = add_patient(seed, "百分%患者", "DEMO00000000000098")
    normal = book(seed, patient_id=1, schedule_id=1)
    wildcard = book(seed, patient_id=wildcard_patient, schedule_id=2)
    add_record(seed, normal, diagnosis="普通诊断")
    add_record(seed, wildcard, diagnosis="百分号诊断")

    page = doctor_client.get("/records", query_string={"patient": "%"})

    assert page.status_code == 200
    assert "百分号诊断" in page.text
    assert "普通诊断" not in page.text


def test_pending_list_only_without_record(doctor_client, seed):
    """TC-QRY-06: the pending list hides registrations that already have a record."""
    pending_one = book(seed, patient_id=1, schedule_id=1)
    pending_two = book(seed, patient_id=2, schedule_id=2)
    done = book(seed, patient_id=3, schedule_id=1)
    add_record(seed, done)

    page = doctor_client.get("/records")

    assert page.status_code == 200
    assert "共 2 条待录入" in page.text
    assert page.text.count(">录入病历<") == 2
    assert pending_one != done and pending_two != done
    assert scalar(seed, "SELECT COUNT(*) FROM registrations") == 3
