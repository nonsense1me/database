# 病历模块字段确认与接口设计（第 1 周）

- 版本：v1.0
- 日期：2026-12-01
- 维护人：小何（病历模块开发 + 系统测试）
- 适用范围：`medical_records` 表、病历录入页、病历查询页
- 上游文档：[数据库字段与模块接口约定（第 1 周）](database-fields-and-module-contract.md)

## 1. 范围与边界

本模块负责「挂号之后医生写下诊疗结论」这一段，即 E-R 图中的「挂号 —1— 生成 —1— 病历」。

包含：

- 按挂号单录入病历（诊断结果、处方）；
- 查看已录入的病历；
- 病历查询（按挂号单号、患者姓名）；
- 保证「一条挂号最多一份病历」。

不包含（仍由对应负责人完成，本模块只读取）：

| 内容 | 负责人 | 本模块的使用方式 |
| --- | --- | --- |
| 六张表的建表脚本、约束、索引 | 小韩 | 直接使用现有 `sql/schema.sql`，不改表结构 |
| 初始化模拟数据 | 小韩 | 读取 `sql/seed.sql` 生成的历史挂号和病历 |
| 挂号主流程、余号扣减 | 小张 | 读取 `registrations`，只改 `status`（见第 3 节） |
| 患者维护、科室/医生维护、排班维护 | 小李、小孙、小韩 | 只读关联展示，不提供维护入口 |

结论：本次不新增表、不新增列、不新增外键，`sql/` 目录不做任何修改。

## 2. 病历录入字段确认

《数据库字段与模块接口约定》第 5 节把「病历是否增加就诊时间/医嘱」列为待确认议题。本模块的确认结论如下。

### 2.1 结论

**不新增列。** 病历只保存 `diagnosis`（诊断结果）和 `prescription`（处方）两项医生书写的内容，其余信息都能从已有的表推导出来：

| 想展示的信息 | 来源 | 是否需要新列 |
| --- | --- | --- |
| 挂号单号、挂号时间、挂号状态 | `registrations.id`、`registered_at`、`status` | 否 |
| 患者姓名 | `patients.name`（经 `registrations.patient_id`） | 否 |
| 就诊医生、职称 | `doctors.name`、`title`（经 `schedules.doctor_id`） | 否 |
| 出诊日期 | `schedules.visit_date` | 否 |
| 科室 | `departments.name` | 否 |

理由：

1. 课程要求的关系模式只有「病历ID、诊断结果、处方、挂号ID」四列，加列会让答辩时关系模式和实际表结构对不上。
2. 就诊时间可以由 `schedules.visit_date` + `registrations.registered_at` 得到，冗余保存会带来"改了排班日期、病历时间没跟着变"的不一致。
3. 表结构归小韩维护，改列要走 DBA 复核；本次不新增列，避免第 2 周联调时出现两份建表脚本。

如果后续确实需要"就诊时间""医嘱"，按下表追加，`registration_id` 关联关系不变：

| 候选列 | 类型 | 触发条件 | 备注 |
| --- | --- | --- | --- |
| `visit_at` | `DATETIME` | 需要记录实际就诊时刻，而不只是排班日期 | 需小韩改 `schema.sql` 并补迁移说明 |
| `advice` | `TEXT` | 需要单独存医嘱（与处方分开） | 与 `prescription` 的边界要写清 |

### 2.2 字段合同（本次实现使用）

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 数据库 | 小何、小张 |
| `diagnosis` | `TEXT` | 非空 | 不能为空、不能只有空白 | 小何 | 小何、小张 |
| `prescription` | `TEXT` | 非空 | 不能为空、不能只有空白 | 小何 | 小何、小张 |
| `registration_id` | `INT UNSIGNED` | 非空 | 唯一 `uq_medical_records_registration`，外键 → `registrations.id` | 小何 | 小何、小张 |

关联键只有一个：`registration_id`。小张交付挂号单号后，小何用它挂病历，不需要再约定别的字段。

## 3. 与挂号状态的联动

合同 2.5 把 `registrations.status` 的「完成」动作划给小何。本模块的约定：

- 录入病历成功时，在**同一个事务**里把该挂号的状态从 `booked` 改成 `completed`；
- 病历写入失败（校验不通过、重复录入、外键不存在）时整笔回滚，挂号状态保持不变；
- 不实现取消/退号，也不回补余号（合同第 4 节第 6 条）。

这样"有病历 = 已就诊"在数据上自洽，演示时可以直接指着 `registrations.status` 说明状态流转。

## 4. 页面与路由

沿用现有挂号的写法：Flask Blueprint + Jinja 模板 + 服务端表单提交，无前端框架、无 AJAX。

| 方法 | 路径 | 用途 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/records` | 病历管理首页 | 上半部分列出待录入病历的挂号，下半部分是病历查询 |
| `GET` | `/registrations/<registration_id>/record` | 单张挂号单的病历页 | 没有病历时显示录入表单，已有病历时显示病历内容 |
| `POST` | `/registrations/<registration_id>/record` | 提交病历录入 | 成功后 `303` 跳回同一个 `GET` 地址 |

路由名：`records.list_records`、`records.record_for_registration`。

页面导航：顶栏新增「病历管理」入口，与「预约挂号」并列。

## 5. 表单字段与校验规则

表单字段名与列名一致（合同第 1 节「表单字段与列名保持一致」）：

| 字段 | 必填 | 规则 | 不满足时 |
| --- | --- | --- | --- |
| `csrf_token` | 是 | 与会话内 token 一致 | `403` |
| `diagnosis` | 是 | 去掉首尾空白后 1–2000 字 | `400`，提示"请填写诊断结果/不能超过 2000 字" |
| `prescription` | 是 | 去掉首尾空白后 1–2000 字 | `400`，提示"请填写处方/不能超过 2000 字" |

补充规则：

1. 只输入空格、换行、制表符视为空，按未填写处理。
2. 长度按字符数（Python `len`）计算，不做字节数限制；汉字、英文、标点各算一个字符。
3. 上限 2000 字是应用层保护，数据库列是 `TEXT`（约 6.5 万字节），不作为唯一防线。
4. 校验失败时保留用户已填内容，不清空表单。
5. 不把诊断结果或处方拼接进 SQL 字符串，统一走参数化查询；查询姓名时对 `%`、`_`、`\` 做转义。

## 6. HTTP 响应约定

沿用合同 3.3 的写法，便于和小张的挂号页保持一致的错误提示风格。

| 情况 | HTTP | 页面提示 |
| --- | --- | --- |
| 录入成功 | `303` → `GET /registrations/<id>/record` | "病历录入成功，病历编号 …" |
| 挂号单号非法（0、负数、非数字、超范围） | `404` | 挂号单不存在 |
| 挂号单不存在 | `404` | 挂号单不存在 |
| CSRF 失效 | `403` | 表单已失效，请刷新页面后重试 |
| 诊断结果或处方为空/超长 | `400` | 逐字段提示 |
| 该挂号单已有病历 | `409` | 该挂号单已录入过病历，一条挂号单只能有一份病历 |
| 数据库不可用 | `503` | 暂时无法访问病历数据，请稍后重试 |

ID 统一按 `1..4294967295` 校验，与合同 3.3 一致。

## 7. 一一对应（1:1）不变量与并发

要求：一条挂号单最多一份病历。

两层防线：

1. **数据库层**（最终防线）：`uq_medical_records_registration UNIQUE (registration_id)`。任何绕过页面的写入也会被拒绝。
2. **应用层**（友好提示）：事务内先 `SELECT ... FROM registrations WHERE id = ? FOR UPDATE` 锁住挂号行，再检查是否已有病历，最后插入。这样两个窗口同时提交时，后一个会等锁，拿到锁后看到已存在的病历，返回 `409` 而不是数据库报错页。

事务边界：

```text
START TRANSACTION
  SELECT id FROM registrations WHERE id = ? FOR UPDATE   -- 挂号不存在 → 404
  SELECT id FROM medical_records WHERE registration_id = ? -- 已存在 → 409
  INSERT INTO medical_records (diagnosis, prescription, registration_id)
  UPDATE registrations SET status = 'completed' WHERE id = ?
COMMIT
```

任一步失败都 `ROLLBACK`，不会出现"病历写了但状态没改"或"状态改了但病历没写"。

## 8. 病历查询规则

| 查询参数 | 类型 | 说明 |
| --- | --- | --- |
| `registration` | 正整数或空 | 按挂号单号精确查询 |
| `patient` | 字符串或空 | 按患者姓名模糊查询（`LIKE %…%`，转义通配符） |

- 两个条件同时给出时取交集；
- 结果按病历编号倒序，最新录入的在前；
- 单次最多返回 100 条，避免演示数据变大后整页拉全表；
- 待录入列表只列出"没有病历的挂号"，按出诊日期倒序，最多 20 条，并显示总数。

## 9. 测试范围

系统测试员角色下覆盖三块，用例清单见[测试用例清单](test-cases.md)，执行结果与缺陷见[测试报告](test-report.docx)和[缺陷跟踪表](defects.md)：

1. 病历模块单测与接口测试（录入成功、重复录入、字段校验、挂号不存在、CSRF、状态联动）；
2. 挂号 → 病历端到端流程（选排班、挂号、录入病历、查看）；
3. 一条挂号最多一份病历的 1:1 验证（应用层 + 数据库层 + 并发）。

## 10. 影响文件清单

| 文件 | 变更类型 | 说明 |
| --- | --- | --- |
| `hospital/records.py` | 新增 | 病历模块 Blueprint：路由、表单校验；CSRF 复用 `hospital/forms.py`
| `hospital/templates/records/list.html` | 新增 | 病历管理页 |
| `hospital/templates/records/form.html` | 新增 | 病历录入/查看页 |
| `hospital/templates/records/error.html` | 新增 | 病历模块的错误页 |
| `hospital/templates/base.html` | 修改 | 顶栏增加「预约挂号 / 病历管理」导航 |
| `hospital/db.py` | 追加 | 病历读写函数，不改动已有函数 |
| `hospital/__init__.py` | 修改 | 注册病历 Blueprint（2 行） |
| `hospital/static/styles.css` | 追加 | 表格、表单、徽标样式 |
| `tests/` | 新增 | 自动化测试（详见测试用例清单） |
| `docs/` | 新增 | 本文档、测试用例清单、缺陷跟踪、测试报告 |
| `sql/` | 不改 | 表结构和模拟数据归小韩维护 |
