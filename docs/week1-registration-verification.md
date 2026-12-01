# 第 1 周挂号流程验证记录

- 日期：2026-12-01
- 执行人：小张
- 分支：`codex/hospital-registration`
- 目的：跑通已有挂号流程，确认六张表字段和跨模块交接字段

## 1. 验证环境

| 项目 | 值 |
| --- | --- |
| Python | 3.11 |
| Flask | 3.1.2 |
| mysql-connector-python | 9.2.0 |
| MySQL | 8.0.46（隔离测试实例，端口 3307） |
| 应用地址 | `http://127.0.0.1:5001` |
| 数据库 | `hospital_registration`，六张表 + `sql/seed.sql` 模拟数据 |

## 2. 启动与初始化

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

$env:MYSQL_HOST = "127.0.0.1"
$env:MYSQL_PORT = "3307"       # 团队本地默认是 3306，测试实例用 3307
$env:MYSQL_USER = "hospital_app"
$env:MYSQL_PASSWORD = "hospital_test_pw"
$env:MYSQL_DATABASE = "hospital_registration"

.\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
.\.venv\Scripts\python.exe -m flask --app hospital run --host 127.0.0.1 --port 5001
```

初始化输出：

```text
Database tables and demo data are ready.
```

## 3. 自动验证脚本

新增 `scripts/smoke_registration.py`，使用标准库 `urllib` 走真实的 HTTP 表单流程（含 CSRF、Cookie 和 303 跳转），不需要浏览器自动化依赖。

```powershell
$env:BASE_URL = "http://127.0.0.1:5001"
.\.venv\Scripts\python.exe scripts\smoke_registration.py
```

实际输出：

```text
booking OK: schedule=2 全科医学科 陈宁 2026-12-01
  remaining 3 -> 2; registrations 0 -> 1
duplicate patient rejected: 409
oversell rejected: schedule=3 remaining=0
SMOKE TEST PASSED
```

## 4. 覆盖的验收点

| 场景 | 操作 | 结果 |
| --- | --- | --- |
| 正常挂号 | 选择余号 3 的排班、患者甲提交 | 303 → 页面显示挂号成功；余号 3→2；新增 1 条挂号 |
| 重复挂号 | 同一患者、同一排班再次提交 | 409；唯一约束拦截，没有新增挂号 |
| 最后一个号 | 选择余号 1 的排班、患者甲提交 | 成功；余号 1→0 |
| 抢最后一个号 | 另一患者对同一排班提交 | 409“已约满”；余号保持 0，没有新增挂号 |
| 筛选 | 按科室、医生查询 | 医生列表受科室限制；排班按日期/科室/医生排序 |
| 过期排班 | 查询条件 `visit_date >= CURRENT_DATE` | 历史排班不出现在可选列表 |

## 5. 结论

- 现有挂号流程可以跑通：页面筛选 → 选择排班 → 选择患者 → 扣余号 → 新增挂号 → 返回挂号单号。
- 六张表的字段和跨模块交接字段已整理到 `docs/database-fields-and-module-contract.md`。
- 第 2 周开始实现“完善排班选择、挂号确认及错误提示”前，需要全组确认合同第 5 节的四个议题，尤其是：
  - 患者是否增加手机号/性别/生日；
  - 排班是否分上午/下午；
  - 挂号是否支持取消；
  - 病历是否增加就诊时间/医嘱。

## 6. 备注

- `sql/seed.sql` 的排班日期按导入当天生成，因此上面的 `2026-12-01/02` 只在 2026-12-01 导入时成立；其他日期重新导入会顺延。
- 该脚本假定数据库是刚导入的模拟数据（患者甲/乙/丙均未预约目标排班）；重复执行前需重新初始化数据库。
