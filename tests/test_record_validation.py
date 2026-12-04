"""Unit tests for the medical record form validation.

These cases need no database: ``parse_record_form`` only inspects the submitted
form, which keeps the fast feedback loop available without MySQL.
"""
import pytest

from hospital.records import TEXT_MAX_LENGTH, parse_record_form


def test_parse_accepts_valid_values():
    values, errors = parse_record_form(
        {"diagnosis": "急性支气管炎", "prescription": "阿莫西林 0.5g 每日三次"}
    )
    assert errors == {}
    assert values == {
        "diagnosis": "急性支气管炎",
        "prescription": "阿莫西林 0.5g 每日三次",
    }


def test_parse_strips_surrounding_whitespace():
    values, errors = parse_record_form({"diagnosis": "  复诊  ", "prescription": "\t多喝水\n"})
    assert errors == {}
    assert values == {"diagnosis": "复诊", "prescription": "多喝水"}


@pytest.mark.parametrize("diagnosis", ["", "   ", "\n\t "])
def test_parse_rejects_blank_diagnosis(diagnosis):
    _, errors = parse_record_form({"diagnosis": diagnosis, "prescription": "处方"})
    assert "diagnosis" in errors
    assert "请填写诊断结果" in errors["diagnosis"]


@pytest.mark.parametrize("prescription", ["", "   ", "\n"])
def test_parse_rejects_blank_prescription(prescription):
    _, errors = parse_record_form({"diagnosis": "诊断", "prescription": prescription})
    assert "prescription" in errors
    assert "请填写处方" in errors["prescription"]


def test_parse_reports_both_fields_at_once():
    _, errors = parse_record_form({})
    assert set(errors) == {"diagnosis", "prescription"}


def test_parse_accepts_exactly_the_limit():
    values, errors = parse_record_form(
        {"diagnosis": "诊" * TEXT_MAX_LENGTH, "prescription": "药" * TEXT_MAX_LENGTH}
    )
    assert errors == {}
    assert len(values["diagnosis"]) == TEXT_MAX_LENGTH


def test_parse_rejects_one_character_over_the_limit():
    _, errors = parse_record_form(
        {"diagnosis": "诊" * (TEXT_MAX_LENGTH + 1), "prescription": "处方"}
    )
    assert "不能超过 {} 字".format(TEXT_MAX_LENGTH) in errors["diagnosis"]


def test_parse_ignores_unknown_fields():
    _, errors = parse_record_form(
        {"diagnosis": "诊断", "prescription": "处方", "registration_id": "1", "extra": "x"}
    )
    assert errors == {}
