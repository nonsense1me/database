"""科室与医生模块的冒烟检查（负责人：小孙）。

对一个正在运行的应用发真实的 HTTP 请求，确认科室、医生页面和挂号页都能打开，
并且“有排班的医生不能换科室”的提示出现在该出现的地方。默认只读，不改任何数据。

    python scripts/smoke_department_doctor.py                # 只读检查
    python scripts/smoke_department_doctor.py --book 4 2     # 另外用排班 4、患者 2 真实挂一次号

``--book`` 会新增一条挂号并扣掉一个余号，只应对测试库使用。
地址默认 http://127.0.0.1:5000，可用环境变量 BASE_URL 修改。
"""
import argparse
import http.cookiejar
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:5000").rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect
)
failures = []


def request(path, data=None):
    body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
    try:
        with opener.open(BASE_URL + path, data=body, timeout=10) as response:
            return response.status, response.read().decode("utf-8"), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8"), error.headers


def check(label, condition, detail=""):
    print("{}  {}{}".format("通过" if condition else "失败", label, "  " + detail if detail else ""))
    if not condition:
        failures.append(label)


def first_id(text, pattern):
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def read_only_checks():
    status, text, _ = request("/")
    check("挂号页可以打开", status == 200 and "预约挂号" in text, "HTTP {}".format(status))
    check("挂号页导航里有科室管理和医生管理", 'href="/departments"' in text and 'href="/doctors"' in text)

    status, text, _ = request("/static/styles.css")
    check("样式表可以加载", status == 200 and ".data-table" in text, "HTTP {}".format(status))

    status, text, _ = request("/departments")
    check("科室列表可以打开", status == 200 and "科室列表" in text, "HTTP {}".format(status))
    department_id = first_id(text, r'href="/departments/(\d+)/edit"')
    check("科室列表里至少有一个科室", department_id is not None)

    status, text, _ = request("/departments/new")
    check("新增科室表单可以打开", status == 200 and 'name="csrf_token"' in text, "HTTP {}".format(status))

    if department_id is not None:
        status, text, _ = request("/departments/{}/edit".format(department_id))
        check("编辑科室表单可以打开", status == 200 and "编辑科室" in text, "HTTP {}".format(status))
        status, text, _ = request("/?department={}".format(department_id))
        check("挂号页按科室筛选可以打开", status == 200, "HTTP {}".format(status))
        status, text, _ = request("/doctors?department={}".format(department_id))
        check("医生列表按科室筛选可以打开", status == 200, "HTTP {}".format(status))

    status, text, _ = request("/doctors/new")
    check("新增医生表单可以打开", status == 200 and 'name="department_id"' in text, "HTTP {}".format(status))

    status, text, _ = request("/doctors")
    check("医生列表可以打开", status == 200 and "医生列表" in text, "HTTP {}".format(status))
    rows = re.findall(r"<tr>(.*?)</tr>", text, flags=re.S)
    with_schedule = next((row for row in rows if "条排班" in row), None)
    without_schedule = next((row for row in rows if "暂无排班" in row), None)
    for row, locked, label in (
        (with_schedule, True, "有排班的医生：编辑页锁定科室并说明原因"),
        (without_schedule, False, "无排班的医生：编辑页可以选择科室"),
    ):
        doctor_id = first_id(row or "", r'href="/doctors/(\d+)/edit"')
        if doctor_id is None:
            print("跳过  {}（当前数据里没有这样的医生）".format(label))
            continue
        status, text, _ = request("/doctors/{}/edit".format(doctor_id))
        shows_lock = "暂不允许更换科室" in text
        check(label, status == 200 and shows_lock == locked, "医生编号 {}".format(doctor_id))

    status, text, _ = request("/departments/4294967295/edit")
    check("不存在的科室返回 404", status == 404 and "科室不存在" in text, "HTTP {}".format(status))
    status, text, _ = request("/doctors/new", {"name": "冒烟检查", "title": "主治医师", "department_id": "1"})
    check("没有 CSRF 令牌的提交被拒绝", status == 403, "HTTP {}".format(status))


def booking_check(schedule_id, patient_id):
    path = "/?schedule={}".format(schedule_id)
    status, text, _ = request(path)
    token = re.search(r'name="csrf_token" value="([^"]+)"', text)
    before = re.search(r'schedule-selected.*?余 (\d+) 号', text, flags=re.S)
    if status != 200 or not token or not before:
        check("排班 {} 可以选择并显示挂号表单".format(schedule_id), False, "HTTP {}".format(status))
        return
    form = {"csrf_token": token.group(1), "schedule": schedule_id, "patient_id": patient_id}
    status, _, headers = request("/registrations", form)
    check("提交挂号后跳转回挂号页", status == 303, "HTTP {}".format(status))
    if status != 303:
        return
    location = urllib.parse.urlsplit(headers["Location"])
    status, text, _ = request(location.path + "?" + location.query)
    after = re.search(r'schedule-selected.*?(?:余 (\d+) 号|已约满)', text, flags=re.S)
    remaining = int(after.group(1) or 0) if after else None
    notice = re.search(r"挂号成功，挂号单号 (\d+)", text)
    check("页面显示挂号成功和单号", notice is not None, notice.group(0) if notice else "")
    check(
        "余号减 1",
        remaining == int(before.group(1)) - 1,
        "{} -> {}".format(before.group(1), remaining),
    )
    status, text, _ = request("/registrations", form)
    check("同一患者重复挂同一排班被拒绝", status == 409 and "已经预约过" in text, "HTTP {}".format(status))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--book", nargs=2, type=int, metavar=("排班编号", "患者编号"),
        help="真实提交一次挂号（会写入数据，只对测试库使用）",
    )
    args = parser.parse_args()
    try:
        read_only_checks()
        if args.book:
            booking_check(*args.book)
    except urllib.error.URLError as error:
        print("无法连接 {}：{}。请先启动应用。".format(BASE_URL, error.reason))
        return 2
    print("\n{} 项失败。".format(len(failures)) if failures else "\n全部通过。")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
