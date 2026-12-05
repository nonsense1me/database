# 数据库字段与模块接口约定（第 1 周）

- 版本：v0.1
- 日期：2026-12-01
- 维护人：小张（挂号与系统设计）
- 适用范围：`codex/hospital-registration` 分支的现有六张表与挂号流程

## 1. 统一约定

| 项目 | 约定 |
| --- | --- |
| 数据库 | MySQL 8.0.16+，InnoDB，`utf8mb4` |
| 主键 | `INT UNSIGNED AUTO_INCREMENT`；对外只使用主键，不用姓名/日期代替 |
| 业务日期 | `DATE`，字符串格式固定为 `YYYY-MM-DD`，例如 `2026-12-02` |
| 时间戳 | `DATETIME`，数据库本地时间（Asia/Shanghai） |
| 布尔值 | 数据库用 `0/1`，Python 用 `bool` |
| 命名 | 表名、列名使用小写 `snake_case`；表单字段与列名保持一致 |
| 空值 | 除明确允许 `NULL` 外均按 `NOT NULL` 处理 |
| 枚举 | 只使用表结构中已定义的取值，不把中文展示名直接写入数据库 |
| 事务 | 涉及“扣余号 + 新增挂号”的操作必须在同一事务中完成 |

## 2. 六张表的字段合同

### 2.1 `departments` 科室

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小孙 | 小韩、小张、小何 |
| `name` | `VARCHAR(60)` | 非空 | 唯一 `uq_departments_name` | 小孙 | 小韩、小张、小何 |

模块交付：`department_id`、`department_name`。医生必须挂在已存在的科室上。

### 2.2 `doctors` 医生

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小孙 | 小韩、小张 |
| `name` | `VARCHAR(60)` | 非空 | — | 小孙 | 小韩、小张 |
| `title` | `VARCHAR(60)` | 非空 | — | 小孙 | 小张（页面展示） |
| `department_id` | `INT UNSIGNED` | 非空 | 外键 → `departments.id` | 小孙 | 小韩、小张 |

模块交付：`doctor_id`、`doctor_name`、`title`、`department_id`。

### 2.3 `schedules` 排班

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小韩 | 小张、小何 |
| `visit_date` | `DATE` | 非空 | 索引 `ix_schedules_visit_date` | 小韩 | 小张 |
| `remaining_slots` | `INT` | 非空 | `CHECK (remaining_slots >= 0)` | 小韩（初始化）、小张（扣减） | 小张 |
| `doctor_id` | `INT UNSIGNED` | 非空 | 外键 → `doctors.id` | 小韩 | 小张 |

唯一约束：`(doctor_id, visit_date)`，即当前版本一位医生一天只有一条排班。

模块交付（小韩 → 小张）：

- `schedule_id`
- `doctor_id`、`doctor_name`、`title`
- `department_id`、`department_name`
- `visit_date`
- `remaining_slots`

小张只读取排班，不新增/修改排班；扣号只通过挂号事务中的条件更新完成。

### 2.4 `patients` 患者

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小李 | 小张、小何 |
| `name` | `VARCHAR(60)` | 非空 | — | 小李 | 小张、小何 |
| `identity_number` | `CHAR(18)` | 非空 | 唯一 `uq_patients_identity_number`，`ascii_bin` | 小李 | 小张 |

模块交付（小李 → 小张）：`patient_id`、`patient_name`、`identity_number`。

当前只保留这三个字段；新增手机号、性别、出生日期等字段前，需要三人确认，避免各模块各写一套。

### 2.5 `registrations` 挂号

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小张 | 小张、小何、小韩 |
| `registered_at` | `DATETIME` | 非空，`CURRENT_TIMESTAMP` | — | 小张 | 小张、小何 |
| `status` | `ENUM('booked','completed')` | 非空，默认 `booked` | — | 小张（创建）；小何（完成） | 全部 |
| `patient_id` | `INT UNSIGNED` | 非空 | 外键 → `patients.id` | 小张 | 小张、小何 |
| `schedule_id` | `INT UNSIGNED` | 非空 | 外键 → `schedules.id` | 小张 | 小张、小何、小韩 |

唯一约束：`(patient_id, schedule_id)`，同一患者不能重复预约同一排班。

模块交付（小张 → 小何）：挂号成功后的 `registration_id`、`patient_id`、`schedule_id`、`registered_at`、`status`。

### 2.6 `medical_records` 病历

| 字段 | 类型 | 空/默认 | 约束 | 写入方 | 读取方 |
| --- | --- | --- | --- | --- | --- |
| `id` | `INT UNSIGNED` | 非空，自增 | 主键 | 小何 | 小何、小张 |
| `diagnosis` | `TEXT` | 非空 | — | 小何 | 小何、小张 |
| `prescription` | `TEXT` | 非空 | — | 小何 | 小何、小张 |
| `registration_id` | `INT UNSIGNED` | 非空 | 唯一，外键 → `registrations.id` | 小何 | 小何、小张 |

一条挂号最多一份病历；`registration_id` 是两边唯一需要约定的关联键。

## 3. 挂号页与 HTTP 字段

### 3.1 页面查询参数

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `department` | 正整数或空 | 科室筛选 |
| `doctor` | 正整数或空 | 医生筛选；必须在科室筛选结果内 |
| `schedule` | 正整数或空 | 当前选中的排班 |

### 3.2 提交挂号表单

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `csrf_token` | 字符串 | 是 | 会话内 CSRF token |
| `patient_id` | 正整数 | 是 | 来自患者模块 |
| `schedule` | 正整数 | 是 | 来自排班模块 |
| `department` | 正整数/空 | 否 | 仅用于提交后回到原筛选上下文 |
| `doctor` | 正整数/空 | 否 | 仅用于提交后回到原筛选上下文 |

### 3.3 响应约定

| 情况 | HTTP | 页面提示 |
| --- | --- | --- |
| 挂号成功 | `303` → `GET /` | “挂号成功，挂号单号 …” |
| 患者/排班参数非法 | `400` | 请选择患者和排班 |
| CSRF 失效 | `403` | 表单已失效，请刷新 |
| 排班不存在、过期或余号为 0 | `409` | 已约满、已过期或不存在 |
| 同一患者重复预约同一排班 | `409` | 已经预约过这个排班 |
| 患者外键不存在 | `400` | 患者不存在 |
| 数据库不可用 | `503` | 暂时无法访问挂号数据 |

ID 统一按 `1..4294967295` 校验；不接受 0、负数、非数字。

## 4. 不变量与并发规则

1. `schedules.remaining_slots >= 0` 由数据库 `CHECK` 保证。
2. 挂号事务先执行：
   `UPDATE schedules SET remaining_slots = remaining_slots - 1 WHERE id=? AND remaining_slots>0 AND visit_date>=CURRENT_DATE`；
   `rowcount=1` 才继续插入挂号，否则回滚。
3. 插入挂号依赖 `(patient_id, schedule_id)` 唯一约束，重复请求不会新增记录。
4. 同一排班上的并发写入由 InnoDB 行锁串行化；只允许成功扣减的次数等于初始余号。
5. 一条挂号最多一份病历，由 `medical_records.registration_id` 唯一约束保证。
6. 当前挂号状态只有 `booked`、`completed`，没有取消/退号；如后续增加取消，必须同时设计余号回补规则。

## 5. 需要全组确认的字段

| 议题 | 现状 | 建议 |
| --- | --- | --- |
| 患者是否增加手机号/性别/生日 | 只有姓名、身份证号 | 若第 2 周小李确实需要，再统一加列，避免小张先写死表单 |
| 排班是否分上午/下午 | 一位医生一天一条排班 | 如小韩要分时段，需要新增 `period` 并调整唯一约束；第 1 周先不改 |
| 挂号状态是否支持取消 | 只有 `booked/completed` | 第 2 周先不做取消；要做则补退号与余号回补事务 |
| 病历是否增加就诊时间/医嘱 | 只有诊断、处方 | 小何确认字段后再加，`registration_id` 关联不变 |

## 6. 第 1 周验收

- [x] 用六张表结构和模拟数据启动 Flask。
- [x] 挂号页能按科室/医生筛选排班。
- [x] 选择有号排班和患者后成功挂号，余号减 1。
- [x] 同一患者重复预约同一排班返回 409。
- [x] 最后一个号被占用后，另一患者再挂号返回 409，余号保持 0。
- [x] 字段合同覆盖六张表和跨模块交接字段。

验证命令与结果见 `docs/week1-registration-verification.md`。
