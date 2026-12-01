"""Interface tests for viewing medical records (TC-VIEW-*)."""
from helpers import add_record, book, record_url


def test_view_existing_record(client, seed):
    """TC-VIEW-01: a registration with a record renders the record, not the form."""
    registration_id = book(seed)
    add_record(seed, registration_id, diagnosis="社区获得性肺炎", prescription="头孢呋辛 1.5g 静滴")

    page = client.get(record_url(registration_id))

    assert page.status_code == 200
    assert "社区获得性肺炎" in page.text
    assert "头孢呋辛 1.5g 静滴" in page.text
    assert "病历编号" in page.text
    assert "保存病历" not in page.text
    assert 'name="diagnosis"' not in page.text


def test_form_for_registration_without_record(client, seed):
    """TC-VIEW-02: a registration without a record shows the entry form."""
    registration_id = book(seed)

    page = client.get(record_url(registration_id))

    assert page.status_code == 200
    assert 'name="diagnosis"' in page.text
    assert 'name="prescription"' in page.text
    assert "保存病历" in page.text
    assert "病历内容" not in page.text


def test_record_page_shows_registration_context(client, seed):
    """TC-VIEW-03: the page carries the patient, department, doctor and date."""
    registration_id = book(seed, patient_id=1, schedule_id=1)
    add_record(seed, registration_id)

    page = client.get(record_url(registration_id))

    assert "测试患者甲" in page.text
    assert "全科医学科" in page.text
    assert "陈宁" in page.text
    assert "主任医师" in page.text
    assert "挂号单 #{}".format(registration_id) in page.text
