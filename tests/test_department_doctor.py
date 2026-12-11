"""科室与医生模块的集成测试（负责人：小孙）。

测试通过 Flask 测试客户端走真实的表单和真实的 MySQL，不使用假数据库。

运行方式（项目根目录）::

    python -m unittest tests.test_department_doctor -v

主机、端口、用户名和密码沿用应用配置。数据库由 MYSQL_TEST_DATABASE 单独指定，
必须以 _test 结尾。未配置时跳过整组；配置了但无法连接或缺少表时，测试报错。
测试会保留以“自动测试”开头的记录，因此请为这组用例单独建库。
不要和 pytest 的 TEST_MYSQL_DATABASE 使用同一个库，pytest 会清空自己的测试库。
"""
import os
import threading
import unittest
import uuid

import mysql.connector
from mysql.connector import errorcode

from hospital import create_app
from helpers import TEST_PASSWORD_HASH

PREFIX = "自动测试"
DEPT_A = PREFIX + "科室甲"
DEPT_B = PREFIX + "科室乙"
DEPT_RENAME = PREFIX + "待改名科室"
DOCTOR_FREE = PREFIX + "无排班医生"
DOCTOR_BUSY = PREFIX + "有排班医生"
DOCTOR_OTHER = PREFIX + "乙科医生"
TITLE = "主治医师"
# 2000 年的排班不会出现在挂号页（挂号页只列出今天及以后的排班）。
PAST_VISIT_DATE = "2000-01-01"
MISSING_ID = 4_294_967_295

connection = None
fixtures = {}


def connection_settings():
    database = os.environ.get("MYSQL_TEST_DATABASE")
    if not database:
        raise unittest.SkipTest("请设置 MYSQL_TEST_DATABASE 后再运行 MySQL 集成测试。")
    if not database.endswith("_test"):
        raise ValueError("MYSQL_TEST_DATABASE 必须是名称以 _test 结尾的独立测试库。")
    return {
        "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER", "hospital_app"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "database": database,
    }


def query(sql, parameters=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchall()


def execute(sql, parameters=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.lastrowid


def ensure_department(name):
    rows = query("SELECT id FROM departments WHERE name = %s", (name,))
    if rows:
        return rows[0][0]
    return execute("INSERT INTO departments (name) VALUES (%s)", (name,))


def ensure_doctor(name, department_id):
    rows = query("SELECT d.id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id WHERE st.name = %s", (name,))
    if rows:
        return rows[0][0]
    staff_id = execute(
        """
        INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type)
        VALUES (%s, %s, %s, %s, 'doctor', 'contract')
        """,
        (uuid.uuid4().hex, name, TITLE, department_id),
    )
    return execute("INSERT INTO doctors (staff_id) VALUES (%s)", (staff_id,))


def ensure_account(role, department_id):
    rows = query("SELECT id FROM sys_accounts WHERE username = %s", ("catalog-test-" + role,))
    if rows:
        return rows[0][0]
    staff_id = execute(
        """
        INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type)
        VALUES (%s, %s, '职员', %s, 'administration', 'contract')
        """,
        (uuid.uuid4().hex, role, department_id),
    )
    return execute(
        "INSERT INTO sys_accounts (staff_id, username, password_hash, role) VALUES (%s, %s, %s, %s)",
        (staff_id, "catalog-test-" + role, TEST_PASSWORD_HASH, role),
    )


def setUpModule():
    global connection
    connection = mysql.connector.connect(
        **connection_settings(), charset="utf8mb4", autocommit=True, connection_timeout=5
    )
    unittest.addModuleCleanup(connection.close)

    fixtures["dept_a"] = ensure_department(DEPT_A)
    fixtures["dept_b"] = ensure_department(DEPT_B)
    fixtures["dept_rename"] = ensure_department(DEPT_RENAME)
    fixtures["admin"] = ensure_account("admin", fixtures["dept_a"])
    fixtures["registrar"] = ensure_account("registrar", fixtures["dept_a"])
    fixtures["doctor_free"] = ensure_doctor(DOCTOR_FREE, fixtures["dept_a"])
    fixtures["doctor_busy"] = ensure_doctor(DOCTOR_BUSY, fixtures["dept_a"])
    fixtures["doctor_other"] = ensure_doctor(DOCTOR_OTHER, fixtures["dept_b"])
    if not query("SELECT 1 FROM schedules WHERE doctor_id = %s", (fixtures["doctor_busy"],)):
        execute(
            "INSERT INTO schedules (visit_date, remaining_slots, doctor_id, department_id) VALUES (%s, 0, %s, %s)",
            (PAST_VISIT_DATE, fixtures["doctor_busy"], fixtures["dept_a"]),
        )


def tearDownModule():
    if connection is not None:
        reset_fixtures()


def reset_fixtures():
    """把固定的测试数据恢复成已知状态，这样用例之间互不影响。"""
    for key, name in (("dept_a", DEPT_A), ("dept_b", DEPT_B), ("dept_rename", DEPT_RENAME)):
        execute("UPDATE departments SET name = %s WHERE id = %s", (name, fixtures[key]))
    for key, name, department in (
        ("doctor_free", DOCTOR_FREE, "dept_a"),
        ("doctor_busy", DOCTOR_BUSY, "dept_a"),
        ("doctor_other", DOCTOR_OTHER, "dept_b"),
    ):
        execute(
            "UPDATE staff SET name = %s, title = %s, department_id = %s WHERE id = (SELECT staff_id FROM doctors WHERE id = %s)",
            (name, TITLE, fixtures[department], fixtures[key]),
        )


def unique_name(label):
    return "{}{}{}".format(PREFIX, label, uuid.uuid4().hex[:8])


def department_name(department_id):
    return query("SELECT name FROM departments WHERE id = %s", (department_id,))[0][0]


def doctor_row(doctor_id):
    return query(
        "SELECT st.name, st.title, st.department_id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id WHERE d.id = %s", (doctor_id,)
    )[0]


def count_departments(name):
    return query("SELECT COUNT(*) FROM departments WHERE name = %s", (name,))[0][0]


def count_doctors(name):
    return query("SELECT COUNT(*) FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id WHERE st.name = %s", (name,))[0][0]


class ModuleTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, MYSQL=connection_settings())

    def setUp(self):
        reset_fixtures()
        self.client = self.app.test_client()
        self.use_account("admin")

    def use_account(self, role):
        with self.client.session_transaction() as session:
            session["account_id"] = fixtures[role]
            session["session_version"] = 1

    def page(self, path):
        response = self.client.get(path)
        return response, response.get_data(as_text=True)

    def submit(self, path, data, token_from=None):
        """先打开表单页拿到 CSRF 令牌，再像浏览器一样提交。"""
        self.client.get(token_from or path)
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        response = self.client.post(path, data={"csrf_token": token, **data})
        return response, response.get_data(as_text=True)

    def follow(self, response):
        self.assertEqual(response.status_code, 303)
        return self.page(response.headers["Location"])


class DepartmentQueryTests(ModuleTestCase):
    def test_list_shows_departments_with_doctor_count(self):
        response, text = self.page("/departments")
        self.assertEqual(response.status_code, 200)
        self.assertIn(DEPT_A, text)
        self.assertIn(DEPT_B, text)

    def test_list_counts_doctors_in_each_department(self):
        # 只查出科室甲这一行：它固定有“无排班医生”和“有排班医生”两位。
        _, text = self.page("/departments?q=" + DEPT_A)
        self.assertIn("2 位医生", text)

    def test_keyword_narrows_the_list(self):
        response, text = self.page("/departments?q=科室甲")
        self.assertEqual(response.status_code, 200)
        self.assertIn(DEPT_A, text)
        self.assertNotIn(DEPT_B, text)

    def test_percent_sign_is_searched_literally(self):
        response, text = self.page("/departments?q=%25")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(DEPT_A, text)

    def test_department_name_is_escaped_in_html(self):
        execute(
            "UPDATE departments SET name = %s WHERE id = %s",
            (PREFIX + "<b>科室", fixtures["dept_rename"]),
        )
        _, text = self.page("/departments")
        self.assertIn(PREFIX + "&lt;b&gt;科室", text)
        self.assertNotIn(PREFIX + "<b>科室", text)


class DepartmentCreateTests(ModuleTestCase):
    def test_create_department(self):
        name = unique_name("新建科室")
        response, _ = self.submit("/departments/new", {"name": name})
        _, text = self.follow(response)
        self.assertEqual(count_departments(name), 1)
        self.assertIn(name, text)
        self.assertIn("已添加", text)

    def test_blank_name_is_rejected(self):
        before = query("SELECT COUNT(*) FROM departments")[0][0]
        response, text = self.submit("/departments/new", {"name": "   "})
        self.assertEqual(response.status_code, 400)
        self.assertIn("请填写科室名称", text)
        self.assertEqual(query("SELECT COUNT(*) FROM departments")[0][0], before)

    def test_name_longer_than_60_characters_is_rejected(self):
        name = PREFIX + "长" * 57  # 61 个字
        response, text = self.submit("/departments/new", {"name": name})
        self.assertEqual(response.status_code, 400)
        self.assertIn("不能超过 60 个字", text)
        self.assertEqual(count_departments(name), 0)

    def test_duplicate_name_is_rejected(self):
        response, text = self.submit("/departments/new", {"name": DEPT_A})
        self.assertEqual(response.status_code, 409)
        self.assertIn("已存在", text)
        self.assertEqual(count_departments(DEPT_A), 1)

    def test_duplicate_name_with_surrounding_spaces_is_rejected(self):
        response, text = self.submit("/departments/new", {"name": "  " + DEPT_A + "  "})
        self.assertEqual(response.status_code, 409)
        self.assertIn("已存在", text)

    def test_missing_csrf_token_is_rejected(self):
        name = unique_name("无令牌科室")
        self.client.get("/departments/new")
        response = self.client.post("/departments/new", data={"name": name})
        self.assertEqual(response.status_code, 403)
        self.assertIn("表单已失效", response.get_data(as_text=True))
        self.assertEqual(count_departments(name), 0)


class DepartmentEditTests(ModuleTestCase):
    def edit_path(self, key="dept_rename"):
        return "/departments/{}/edit".format(fixtures[key])

    def test_edit_form_shows_current_name(self):
        response, text = self.page(self.edit_path())
        self.assertEqual(response.status_code, 200)
        self.assertIn('value="{}"'.format(DEPT_RENAME), text)

    def test_rename_department(self):
        new_name = PREFIX + "已改名科室"
        response, _ = self.submit(self.edit_path(), {"name": new_name})
        _, text = self.follow(response)
        self.assertEqual(department_name(fixtures["dept_rename"]), new_name)
        self.assertIn("已更新", text)

    def test_rename_trims_and_collapses_spaces(self):
        response, _ = self.submit(self.edit_path(), {"name": "  自动测试   改名  科室 "})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(department_name(fixtures["dept_rename"]), "自动测试 改名 科室")

    def test_saving_without_change_is_not_a_duplicate(self):
        response, _ = self.submit(self.edit_path(), {"name": DEPT_RENAME})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(department_name(fixtures["dept_rename"]), DEPT_RENAME)

    def test_rename_to_existing_name_is_rejected(self):
        response, text = self.submit(self.edit_path(), {"name": DEPT_A})
        self.assertEqual(response.status_code, 409)
        self.assertIn("已存在", text)
        self.assertEqual(department_name(fixtures["dept_rename"]), DEPT_RENAME)

    def test_blank_name_is_rejected(self):
        response, text = self.submit(self.edit_path(), {"name": ""})
        self.assertEqual(response.status_code, 400)
        self.assertIn("请填写科室名称", text)
        self.assertEqual(department_name(fixtures["dept_rename"]), DEPT_RENAME)

    def test_renamed_department_shows_on_its_doctors(self):
        new_name = PREFIX + "科室甲新名"
        response, _ = self.submit(self.edit_path("dept_a"), {"name": new_name})
        self.assertEqual(response.status_code, 303)
        _, text = self.page("/doctors?q=无排班")
        self.assertIn(new_name, text)

    def test_unknown_department_returns_404(self):
        response, text = self.page("/departments/{}/edit".format(MISSING_ID))
        self.assertEqual(response.status_code, 404)
        self.assertIn("科室不存在", text)

    def test_zero_id_returns_404(self):
        response, _ = self.page("/departments/0/edit")
        self.assertEqual(response.status_code, 404)


class DoctorQueryTests(ModuleTestCase):
    def test_list_shows_title_and_department(self):
        response, text = self.page("/doctors?q=" + DOCTOR_FREE)
        self.assertEqual(response.status_code, 200)
        self.assertIn(DOCTOR_FREE, text)
        self.assertIn(TITLE, text)
        self.assertIn(DEPT_A, text)

    def test_department_filter(self):
        response, text = self.page("/doctors?department={}".format(fixtures["dept_a"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(DOCTOR_FREE, text)
        self.assertIn(DOCTOR_BUSY, text)
        self.assertNotIn(DOCTOR_OTHER, text)

    def test_name_keyword(self):
        response, text = self.page("/doctors?q=无排班")
        self.assertEqual(response.status_code, 200)
        self.assertIn(DOCTOR_FREE, text)
        self.assertNotIn(DOCTOR_BUSY, text)

    def test_underscore_is_searched_literally(self):
        response, text = self.page("/doctors?q=_")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(DOCTOR_FREE, text)

    def test_list_shows_schedule_count(self):
        _, text = self.page("/doctors?q=" + DOCTOR_BUSY)
        self.assertIn("1 条排班", text)


class DoctorCreateTests(ModuleTestCase):
    def form(self, **overrides):
        # 新建的医生放在科室乙，科室甲始终保持两位固定医生。
        data = {
            "name": unique_name("新建医生"),
            "title": TITLE,
            "department_id": str(fixtures["dept_b"]),
        }
        data.update(overrides)
        return data

    def test_form_offers_existing_departments(self):
        response, text = self.page("/doctors/new")
        self.assertEqual(response.status_code, 200)
        self.assertIn(DEPT_A, text)
        self.assertIn(DEPT_B, text)

    def test_create_doctor(self):
        data = self.form()
        response, _ = self.submit("/doctors/new", data)
        _, text = self.follow(response)
        rows = query(
            "SELECT st.title, st.department_id FROM doctors AS d JOIN staff AS st ON st.id = d.staff_id WHERE st.name = %s", (data["name"],)
        )
        self.assertEqual(rows, [(TITLE, fixtures["dept_b"])])
        self.assertIn("已添加", text)

    def test_blank_name_is_rejected(self):
        response, text = self.submit("/doctors/new", self.form(name="  "))
        self.assertEqual(response.status_code, 400)
        self.assertIn("请填写医生姓名", text)

    def test_blank_title_is_rejected(self):
        data = self.form(title="")
        response, text = self.submit("/doctors/new", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("请填写职称", text)
        self.assertEqual(count_doctors(data["name"]), 0)

    def test_missing_department_is_rejected(self):
        data = self.form(department_id="")
        response, text = self.submit("/doctors/new", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("请选择所属科室", text)
        self.assertEqual(count_doctors(data["name"]), 0)

    def test_unknown_department_is_rejected(self):
        data = self.form(department_id=str(MISSING_ID))
        response, text = self.submit("/doctors/new", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("所选科室不存在", text)
        self.assertEqual(count_doctors(data["name"]), 0)

    def test_rejected_form_keeps_what_was_typed(self):
        data = self.form(title="")
        _, text = self.submit("/doctors/new", data)
        self.assertIn('value="{}"'.format(data["name"]), text)

    def test_missing_csrf_token_is_rejected(self):
        data = self.form()
        self.client.get("/doctors/new")
        response = self.client.post("/doctors/new", data=data)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(count_doctors(data["name"]), 0)


class DoctorEditTests(ModuleTestCase):
    def edit_path(self, key):
        return "/doctors/{}/edit".format(fixtures[key])

    def form(self, **overrides):
        data = {
            "name": DOCTOR_FREE,
            "title": TITLE,
            "department_id": str(fixtures["dept_a"]),
        }
        data.update(overrides)
        return data

    def test_doctor_without_schedule_can_change_department(self):
        response, _ = self.submit(
            self.edit_path("doctor_free"), self.form(department_id=str(fixtures["dept_b"]))
        )
        _, text = self.follow(response)
        self.assertEqual(
            doctor_row(fixtures["doctor_free"]), (DOCTOR_FREE, TITLE, fixtures["dept_b"])
        )
        self.assertIn("已更新", text)

    def test_doctor_with_schedule_cannot_change_department(self):
        response, text = self.submit(
            self.edit_path("doctor_busy"),
            self.form(name=DOCTOR_BUSY, department_id=str(fixtures["dept_b"])),
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("已有排班", text)
        self.assertEqual(
            doctor_row(fixtures["doctor_busy"]), (DOCTOR_BUSY, TITLE, fixtures["dept_a"])
        )

    def test_rejected_department_change_does_not_save_other_fields(self):
        self.submit(
            self.edit_path("doctor_busy"),
            self.form(name=DOCTOR_BUSY + "改", department_id=str(fixtures["dept_b"])),
        )
        self.assertEqual(
            doctor_row(fixtures["doctor_busy"]), (DOCTOR_BUSY, TITLE, fixtures["dept_a"])
        )

    def test_doctor_with_schedule_can_change_name_and_title(self):
        response, _ = self.submit(
            self.edit_path("doctor_busy"),
            self.form(name=DOCTOR_BUSY + "改", title="副主任医师"),
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            doctor_row(fixtures["doctor_busy"]),
            (DOCTOR_BUSY + "改", "副主任医师", fixtures["dept_a"]),
        )

    def test_department_change_sees_a_schedule_added_at_the_same_time(self):
        """另一个事务正在给医生加排班时，更换科室要等它结束，并按最新结果拒绝。

        为了不留下新数据，这里把“有排班医生”的那条排班临时转到“无排班医生”名下，
        效果等同于排班模块正在为这位医生新增排班；用例结束后再转回去。
        """
        free, busy = fixtures["doctor_free"], fixtures["doctor_busy"]
        self.addCleanup(
            execute, "UPDATE schedules SET doctor_id = %s WHERE doctor_id = %s", (busy, free)
        )
        other = mysql.connector.connect(
            **connection_settings(), charset="utf8mb4", autocommit=False, connection_timeout=5
        )
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute(
                "UPDATE schedules SET doctor_id = %s WHERE doctor_id = %s", (free, busy)
            )  # 尚未提交

        result = {}

        def change_department():
            response, text = self.submit(
                self.edit_path("doctor_free"), self.form(department_id=str(fixtures["dept_b"]))
            )
            result["status"], result["text"] = response.status_code, text

        thread = threading.Thread(target=change_department)
        thread.start()
        thread.join(timeout=1.5)
        self.assertTrue(thread.is_alive(), "更换科室没有等待正在进行的排班写入")
        other.commit()
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive())

        self.assertEqual(result["status"], 409)
        self.assertIn("已有排班", result["text"])
        self.assertEqual(doctor_row(free), (DOCTOR_FREE, TITLE, fixtures["dept_a"]))

    def test_edit_form_explains_why_department_is_locked(self):
        response, text = self.page(self.edit_path("doctor_busy"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("暂不允许更换科室", text)

    def test_edit_form_does_not_lock_doctor_without_schedule(self):
        response, text = self.page(self.edit_path("doctor_free"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("暂不允许更换科室", text)

    def test_unknown_department_is_rejected(self):
        response, text = self.submit(
            self.edit_path("doctor_free"), self.form(department_id=str(MISSING_ID))
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("所选科室不存在", text)
        self.assertEqual(
            doctor_row(fixtures["doctor_free"]), (DOCTOR_FREE, TITLE, fixtures["dept_a"])
        )

    def test_blank_fields_are_rejected(self):
        response, text = self.submit(
            self.edit_path("doctor_free"), self.form(name="", title=" ")
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("请填写医生姓名", text)
        self.assertIn("请填写职称", text)
        self.assertEqual(
            doctor_row(fixtures["doctor_free"]), (DOCTOR_FREE, TITLE, fixtures["dept_a"])
        )

    def test_unknown_doctor_returns_404(self):
        response, text = self.page("/doctors/{}/edit".format(MISSING_ID))
        self.assertEqual(response.status_code, 404)
        self.assertIn("医生不存在", text)

    def test_posting_to_unknown_doctor_returns_404(self):
        # 不存在的医生没有表单页，令牌从新增页取，模拟“表单打开后医生已不存在”。
        response, _ = self.submit(
            "/doctors/{}/edit".format(MISSING_ID), self.form(), token_from="/doctors/new"
        )
        self.assertEqual(response.status_code, 404)


class DatabaseConstraintTests(ModuleTestCase):
    """不经过页面，直接确认数据库自身的约束还在起作用。"""

    def test_department_name_is_unique_in_the_database(self):
        with self.assertRaises(mysql.connector.IntegrityError) as raised:
            execute("INSERT INTO departments (name) VALUES (%s)", (DEPT_A,))
        self.assertEqual(raised.exception.errno, errorcode.ER_DUP_ENTRY)

    def test_staff_must_reference_an_existing_department(self):
        with self.assertRaises(mysql.connector.IntegrityError) as raised:
            execute(
                "INSERT INTO staff (staff_no, name, title, department_id, staff_category, employment_type) "
                "VALUES ('MISSING-DEP', %s, %s, %s, 'doctor', 'contract')",
                (PREFIX + "无科室医生", TITLE, MISSING_ID),
            )
        # MySQL 对权限较小的账号返回通用的 1216，对其他账号返回 1452，两者都表示外键拦截。
        self.assertIn(
            raised.exception.errno,
            (errorcode.ER_NO_REFERENCED_ROW, errorcode.ER_NO_REFERENCED_ROW_2),
        )

    def test_department_name_cannot_be_null(self):
        with self.assertRaises(mysql.connector.IntegrityError) as raised:
            execute("INSERT INTO departments (name) VALUES (NULL)")
        self.assertEqual(raised.exception.errno, errorcode.ER_BAD_NULL_ERROR)


class BookingPageTests(ModuleTestCase):
    """挂号页（小张的模块）仍然能用本模块维护的科室和医生数据。"""

    def test_catalog_form_head_requests_do_not_require_csrf(self):
        paths = (
            "/departments/new",
            "/departments/{}/edit".format(fixtures["dept_a"]),
            "/doctors/new",
            "/doctors/{}/edit".format(fixtures["doctor_free"]),
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.head(path).status_code, 200)

    def test_booking_page_lists_maintained_departments(self):
        self.use_account("registrar")
        response, text = self.page("/booking")
        self.assertEqual(response.status_code, 200)
        self.assertIn(DEPT_A, text)
        self.assertIn("预约挂号", text)

    def test_booking_page_filters_doctors_by_department(self):
        self.use_account("registrar")
        response, text = self.page("/booking?department={}".format(fixtures["dept_a"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(DOCTOR_FREE, text)
        self.assertNotIn(DOCTOR_OTHER, text)

    def test_booking_page_accepts_doctor_filter(self):
        self.use_account("registrar")
        response, text = self.page(
            "/booking?department={}&doctor={}".format(fixtures["dept_a"], fixtures["doctor_busy"])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("当前条件下没有出诊排班", text)

    def test_navigation_links_to_both_maintenance_pages(self):
        _, text = self.page("/departments")
        self.assertIn('href="/departments"', text)
        self.assertIn('href="/doctors"', text)


if __name__ == "__main__":
    unittest.main()
