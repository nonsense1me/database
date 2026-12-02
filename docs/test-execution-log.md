# 病历模块与系统测试自动化执行日志

本文件由一次真实执行自动生成，供《[测试报告](test-report.docx)》与答辩复核使用。

| 项目 | 值 |
| --- | --- |
| 执行时间 | 2026-12-02 14:05:18 |
| 执行命令 | `.venv\Scripts\python.exe -m pytest tests -v` |
| 工作目录 | 仓库根目录 |
| Python | 3.14.7 |
| pytest | 9.2.0 |
| Flask | 3.1.3 |
| mysql-connector-python | 9.7.0 |
| 数据库 | MySQL 26.7.0 @ 127.0.0.1:3307，测试库 `hospital_registration_test` |
| 退出码 | `0`（通过） |
| 汇总 | ============================= 48 passed in 6.73s ============================== |

## 按文件统计

| 测试文件 | 执行函数数 |
| --- | --- |
| `tests/test_record_entry.py` | 19 |
| `tests/test_record_one_to_one.py` | 3 |
| `tests/test_record_query.py` | 6 |
| `tests/test_record_validation.py` | 12 |
| `tests/test_record_view.py` | 3 |
| `tests/test_system_flow.py` | 5 |
| **合计** | **48** |

## 完整输出

```text
============================= test session starts =============================
platform win32 -- Python 3.14.7, pytest-9.2.0, pluggy-1.7.0 -- D:\DaSanshang\数据库\DAZUOYE\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\DaSanshang\数据库\DAZUOYE
configfile: pytest.ini
collecting ... collected 48 items

tests/test_record_entry.py::test_create_record_success PASSED            [  2%]
tests/test_record_entry.py::test_create_record_marks_registration_completed PASSED [  4%]
tests/test_record_entry.py::test_duplicate_record_rejected PASSED        [  6%]
tests/test_record_entry.py::test_empty_diagnosis_rejected PASSED         [  8%]
tests/test_record_entry.py::test_empty_prescription_rejected PASSED      [ 10%]
tests/test_record_entry.py::test_whitespace_only_rejected PASSED         [ 12%]
tests/test_record_entry.py::test_too_long_diagnosis_rejected PASSED      [ 14%]
tests/test_record_entry.py::test_max_length_accepted PASSED              [ 16%]
tests/test_record_entry.py::test_values_are_stripped PASSED              [ 18%]
tests/test_record_entry.py::test_multiline_prescription_preserved PASSED [ 20%]
tests/test_record_entry.py::test_html_is_escaped PASSED                  [ 22%]
tests/test_record_entry.py::test_missing_csrf_rejected PASSED            [ 25%]
tests/test_record_entry.py::test_wrong_csrf_rejected PASSED              [ 27%]
tests/test_record_entry.py::test_unknown_registration_returns_404 PASSED [ 29%]
tests/test_record_entry.py::test_invalid_registration_id_returns_404[0] PASSED [ 31%]
tests/test_record_entry.py::test_invalid_registration_id_returns_404[-1] PASSED [ 33%]
tests/test_record_entry.py::test_invalid_registration_id_returns_404[abc] PASSED [ 35%]
tests/test_record_entry.py::test_invalid_registration_id_returns_404[4294967296] PASSED [ 37%]
tests/test_record_entry.py::test_create_record_rolls_back_on_missing_registration PASSED [ 39%]
tests/test_record_one_to_one.py::test_unique_constraint_blocks_second_record PASSED [ 41%]
tests/test_record_one_to_one.py::test_concurrent_submissions_keep_single_record PASSED [ 43%]
tests/test_record_one_to_one.py::test_data_layer_duplicate_detected PASSED [ 45%]
tests/test_record_query.py::test_query_by_registration_id PASSED         [ 47%]
tests/test_record_query.py::test_query_by_patient_name PASSED            [ 50%]
tests/test_record_query.py::test_query_combines_filters PASSED           [ 52%]
tests/test_record_query.py::test_query_without_match_shows_empty_state PASSED [ 54%]
tests/test_record_query.py::test_query_escapes_wildcards PASSED          [ 56%]
tests/test_record_query.py::test_pending_list_only_without_record PASSED [ 58%]
tests/test_record_validation.py::test_parse_accepts_valid_values PASSED  [ 60%]
tests/test_record_validation.py::test_parse_strips_surrounding_whitespace PASSED [ 62%]
tests/test_record_validation.py::test_parse_rejects_blank_diagnosis[] PASSED [ 64%]
tests/test_record_validation.py::test_parse_rejects_blank_diagnosis[   ] PASSED [ 66%]
tests/test_record_validation.py::test_parse_rejects_blank_diagnosis[\n\t ] PASSED [ 68%]
tests/test_record_validation.py::test_parse_rejects_blank_prescription[] PASSED [ 70%]
tests/test_record_validation.py::test_parse_rejects_blank_prescription[   ] PASSED [ 72%]
tests/test_record_validation.py::test_parse_rejects_blank_prescription[\n] PASSED [ 75%]
tests/test_record_validation.py::test_parse_reports_both_fields_at_once PASSED [ 77%]
tests/test_record_validation.py::test_parse_accepts_exactly_the_limit PASSED [ 79%]
tests/test_record_validation.py::test_parse_rejects_one_character_over_the_limit PASSED [ 81%]
tests/test_record_validation.py::test_parse_ignores_unknown_fields PASSED [ 83%]
tests/test_record_view.py::test_view_existing_record PASSED              [ 85%]
tests/test_record_view.py::test_form_for_registration_without_record PASSED [ 87%]
tests/test_record_view.py::test_record_page_shows_registration_context PASSED [ 89%]
tests/test_system_flow.py::test_end_to_end_booking_then_record PASSED    [ 91%]
tests/test_system_flow.py::test_record_does_not_change_remaining_slots PASSED [ 93%]
tests/test_system_flow.py::test_booking_page_regression PASSED           [ 95%]
tests/test_system_flow.py::test_navigation_between_pages PASSED          [ 97%]
tests/test_system_flow.py::test_pending_record_appears_after_booking PASSED [100%]

============================= 48 passed in 6.73s ==============================
```
