# 预约·签到·接诊状态与号源接口约定（Z1）

- 版本：v0.1（草案，待韩云倩确认后冻结）
- 日期：2026-12-09
- 起草：张凌昊（排班放号、挂号退号与候诊结算）
- 协作方：韩云倩（账号/权限/DDL 收口）、孙华为（排班与停诊表单）、何欣忆（医生工作台）、李康（患者端）
- 适用范围：`registrations`、`schedules`、`patients` 三张表的状态与号源语义；A2–A8 验收场景

> 本文只定义**字段、状态、锁顺序、返回值和口径**，不含实现。第 7 节列出需要韩云倩收口的 DDL，
> 在 DDL 落地前，第 4–6 节的接口按“已有字段可支持”的部分先实现。

---

## 1. 状态机（核心六态）

`registrations.status` 扩展为六个取值，一处定义、全组共用：

| 状态 | 含义 | 是否占用号源 | 患者端可见 | 可转出到 |
|---|---|---|---|---|
| `booked` | 已预约、未签到 | 是 | 是（待就诊） | `checked_in` / `cancelled` / `no_show` |
| `checked_in` | 已签到、候诊中 | 是 | 是（候诊 N 号） | `completed` / `no_show`（过号未复签） |
| `completed` | 已接诊、病历已确认 | 是（已消费） | 是（可查病历） | 不转出（只能修订病历） |
| `cancelled` | 已取消（患者/窗口/停诊） | **否**（见 §5） | 是（已取消） | 不转出（需重新预约） |
| `no_show` | 未到诊（爽约） | **否**（不返号，见 §5） | 是（未到诊） | 不转出 |
| `missed` | 过号（叫号未到，保留复签资格） | 是 | 是（可复签） | `checked_in`（复签）/ `no_show` |

约定：

1. **只有 `booked` 和 `missed` 允许“取消/复签”类操作**，`completed` 一律拒绝。
2. `missed` 是 `checked_in` 的异常分支，**不复位号源**，复签后回到 `checked_in` 并领取新队尾号。
3. 状态变更必须写 `status_changed_at` 与 `status_changed_by`（账号 id），审计在本事务内落库。

---

## 2. 字段约定

### 2.1 `registrations` 新增

| 字段 | 类型 | 说明 |
|---|---|---|
| `checkin_code` | `CHAR(12)` | 核销码，唯一范围见 §3；窗口/自助共用 |
| `checked_in_at` | `DATETIME NULL` | 签到时刻，`checked_in` 起必填 |
| `queue_no` | `INT UNSIGNED NULL` | 当日候诊序号，按 `(schedule_id)` 内自增 |
| `missed_at` | `DATETIME NULL` | 过号时刻 |
| `no_show_at` | `DATETIME NULL` | 未到诊结算时刻 |
| `status_changed_at` | `DATETIME NOT NULL` | 每次状态变更刷新 |
| `status_changed_by` | `INT UNSIGNED NULL` | 操作账号（`sys_accounts.id`），系统自动触发为 NULL |
| `confirm_doctor_id` | `INT UNSIGNED NULL` | 实际接诊医生（A9 越权与审计依赖） |
| `revised_from_id` | `INT UNSIGNED NULL` | 病历修订链（由何欣忆使用，本表只留位） |

已有的 `actual_fee`（费用快照）、`cancelled_*`（退号快照）继续保留，语义不变：
**下单时写 `actual_fee`，之后医生调价不影响历史单据。**

### 2.2 `schedules` 新增

| 字段 | 类型 | 说明 |
|---|---|---|
| `start_time` / `end_time` | `TIME` | 由 `time_slot` 推导并落库，便于 SQL 直接算时间窗 |
| `book_open_at` | `DATETIME` | 放号时刻，默认 `visit_date - 14 天 00:00` |
| `book_close_at` | `DATETIME` | 停挂时刻，默认开诊前 120 分钟 |
| `status` | `ENUM('open','suspended','closed')` | `suspended`=停诊，见 §4.4 |

`time_slot` 与时间段的对应（演示口径，见 §8）：

| `time_slot` | `start_time` | `end_time` |
|---|---|---|
| `AM` | 08:00 | 12:00 |
| `PM` | 13:00 | 17:00 |
| `FULL` | 08:00 | 17:00（仅历史存量，新排班不得选） |

### 2.3 `patients` 新增

| 字段 | 类型 | 说明 |
|---|---|---|
| `verification` | `ENUM('online_unverified','verified')` | 线上开户默认未核验；窗口核验后置 `verified` |
| `phone` | `VARCHAR(20) NULL` | 核验与找回密码用，脱敏展示 |

---

## 3. 核销码与预约编号

| 项 | 约定 |
|---|---|
| 预约编号 | 沿用 `registrations.id`，对外展示为 6 位补零字符串（`000123`），不再另外造号 |
| 核销码 | 12 位大写字母数字，去掉易混字符（`0O1IL`）；**唯一范围 = 全库唯一**，便于窗口只凭码定位 |
| 生成方式 | 应用层随机 + 唯一索引兜底；冲突时重试 3 次后返回 500 |
| 有效期 | 与预约同生命周期，取消后作废（不回收复用） |

---

## 4. 号源事务与锁顺序

### 4.1 统一锁顺序（所有写路径必须遵守）

```
锁 schedules 行（SELECT ... FOR UPDATE）
  → 锁 registrations 命中行（FOR UPDATE / FOR SHARE）
    → 更新 schedules.remaining_slots
      → 写/改 registrations
```

- **禁止反向**：先锁挂号再锁排班会造成与签到、退号路径交叉死锁。
- 跨排班的校验（同日同科第 2 号）只读，不加锁，靠 §4.2 的限号 SQL 在同一事务内复查。

### 4.2 限号规则（Z2）

| 规则 | 判定 | 冲突返回 |
|---|---|---|
| 同日同科 | 同一患者、同一 `visit_date`、同一 `department_id`，有效状态（非 `cancelled`/`no_show`）最多 1 条 | `429 LIMIT_DAY_DEPT` |
| 同时段 | 同一患者、同一 `visit_date`、同一 `time_slot`，最多 2 条 | `429 LIMIT_SLOT` |
| 未核验 | `patients.verification = 'online_unverified'` 时最多 1 条有效预约 | `429 LIMIT_UNVERIFIED` |
| 退号冷却 | 同一患者 7 日内**主动退号**（`cancelled` 且非停诊）≥ 3 次，暂停线上预约 | `429 LIMIT_REFUND_COOLDOWN` |
| 爽约冻结 | 90 日内 `no_show` ≥ 2 次，冻结线上预约 7 天（窗口仍可受理） | `429 FROZEN_NO_SHOW` |

限号在**扣号之前**校验，且与扣号同事务；命中任一规则时不扣号、不产生挂号记录。

### 4.3 放号与停挂

- 可预约窗口：`visit_date ∈ [今天, 今天 + 14 天]`
- 放号：`now >= book_open_at`；停挂：`now < book_close_at`
- 窗口不足时返回 `409 BOOK_WINDOW_CLOSED`（与“号满”区分，便于前端提示不同文案）

### 4.4 停诊（停诊由孙华为的表单触发，调用本模块事务）

停诊 = 同事务完成三步：

1. `schedules.status = 'suspended'`，记录停诊原因与操作人；
2. 该排班下 `booked` / `checked_in` 的挂号全部转 `cancelled`，写 `cancelled_by_reason = 'suspended'`；
3. **不返号**（排班本身已停诊，号源失去意义），并给患者端生成停诊通知记录。

若存在 `checked_in` 已开始接诊的记录：**先阻止整场停诊**，提示“有接诊中记录，请先处理”，由医生结束后再停诊。

---

## 5. 未返号口径（对账用，A5/A8 依赖）

| 场景 | 号源是否返还 | 对账口径 |
|---|---|---|
| 患者/窗口主动退号（`book_close_at` 前） | **返 1** | 占用结束，`remaining_slots + 1` |
| 停诊取消（`suspended`） | **不返** | 排班整体作废，按“整场占用”计 |
| 未到诊 `no_show` | **不返** | 视为已消费一个号源 |
| 过号 `missed` 后复签 | 不涉及 | 仍是同一占用 |
| 重复退号、重复结算 | 只生效一次 | 以受影响行数 = 1 判定成功 |

对账 SQL 必须**分别**统计“仍可就诊的占用”和“已终止但未返号的占用”，不能只按 `status='booked'` 计数：

```sql
-- 每个排班：剩余号 + 各类占用 = 初始号源（initial_slots 需在 schedules 留档）
SELECT s.id,
       s.remaining_slots,
       SUM(r.status IN ('booked','checked_in','missed','completed')) AS live_hold,
       SUM(r.status IN ('no_show'))                                  AS consumed_hold,
       SUM(r.status = 'cancelled' AND r.cancelled_by_reason = 'user') AS returned_hold
FROM schedules s LEFT JOIN registrations r ON r.schedule_id = s.id
GROUP BY s.id;
```

---

## 6. 对外接口（返回值约定）

统一错误体：`{"code": "...", "message": "..."}`，HTTP 状态与业务码分离。

| 函数 | 入参 | 成功返回 | 失败码 |
|---|---|---|---|
| `book(patient_id, schedule_id, actor)` | 患者、排班、操作账号 | `{"registration_id", "serial", "checkin_code", "actual_fee", "status": "booked"}` | `SCHEDULE_UNAVAILABLE / BOOK_WINDOW_CLOSED / LIMIT_* / FROZEN_NO_SHOW / DUPLICATE` |
| `cancel(registration_id, actor, reason)` | 挂号、操作账号、原因 | `{"status": "cancelled", "slot_returned": true/false}` | `REGISTRATION_CLOSED / NOT_OWNER / REFUND_DEADLINE_PASSED` |
| `suspend(schedule_id, actor, reason)` | 排班、操作账号、原因 | `{"cancelled_count", "blocked_by": null}` | `HAS_IN_CONSULTATION` |
| `check_in(registration_id, actor)` | 挂号、操作账号 | `{"status": "checked_in", "queue_no"}` | `CHECKIN_WINDOW_CLOSED / WRONG_VERIFICATION / ALREADY_CHECKED_IN` |
| `call_next(schedule_id, actor)` | 排班、医生账号 | `{"registration_id", "queue_no"}` 或 `null` | `NOT_OWNER` |
| `mark_missed(registration_id, actor)` | 挂号、医生账号 | `{"status": "missed"}` | `NOT_CHECKED_IN / NOT_OWNER` |
| `recheck(registration_id, actor)` | 挂号、医生账号 | `{"status": "checked_in", "queue_no"}`（新队尾号） | `NOT_MISSED / WINDOW_CLOSED` |
| `settle_no_show(now)` | 当前时间 | `{"settled": n}` | 幂等，无副作用 |
| `freeze_status(patient_id)` | 患者 | `{"frozen_until", "no_show_count"}` | — |

### 6.1 与孙华为的约定（停诊）

- 表单提交只调用 `suspend(schedule_id, actor, reason)`，**不直接改 `registrations`**。
- 前端展示 `blocked_by = HAS_IN_CONSULTATION` 时，提示“该时段有接诊中记录，暂不能整场停诊”。

### 6.2 与何欣忆的约定（队列）

- 队列排序：`queue_no ASC`，`missed` 不阻塞后续，复签的拿新 `queue_no` 排到队尾。
- 医生只能操作**本人排班**下的挂号；归属校验在 `db` 层用 `doctor_id` 参数完成，路由层不重复判断。

---

## 7. 需要韩云倩收口的 DDL（本节是 Z1 的交付清单）

```sql
-- registrations：状态扩展 + 签到/审计字段
ALTER TABLE registrations
  MODIFY status ENUM('booked','checked_in','completed','cancelled','no_show','missed')
         NOT NULL DEFAULT 'booked',
  ADD COLUMN checkin_code CHAR(12) NULL,
  ADD COLUMN checked_in_at DATETIME NULL,
  ADD COLUMN queue_no INT UNSIGNED NULL,
  ADD COLUMN missed_at DATETIME NULL,
  ADD COLUMN no_show_at DATETIME NULL,
  ADD COLUMN status_changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ADD COLUMN status_changed_by INT UNSIGNED NULL,
  ADD COLUMN cancelled_by_reason ENUM('user','counter','suspended','no_show') NULL,
  ADD COLUMN confirm_doctor_id INT UNSIGNED NULL,
  ADD UNIQUE KEY uq_registrations_checkin_code (checkin_code),
  ADD UNIQUE KEY uq_registrations_queue (schedule_id, queue_no);

-- schedules：时间窗与停诊
ALTER TABLE schedules
  ADD COLUMN start_time TIME NOT NULL DEFAULT '08:00:00',
  ADD COLUMN end_time TIME NOT NULL DEFAULT '17:00:00',
  ADD COLUMN book_open_at DATETIME NULL,
  ADD COLUMN book_close_at DATETIME NULL,
  ADD COLUMN status ENUM('open','suspended','closed') NOT NULL DEFAULT 'open',
  ADD COLUMN initial_slots INT NULL,
  ADD COLUMN suspend_reason VARCHAR(200) NULL;

-- patients：核验状态
ALTER TABLE patients
  ADD COLUMN verification ENUM('online_unverified','verified') NOT NULL DEFAULT 'verified',
  ADD COLUMN phone VARCHAR(20) NULL;
```

> `initial_slots` 是为了对账：`remaining_slots + 已返还 + 未返号占用` 必须等于初始号源，
> 否则只能靠日志倒推。建议在排班创建时写入，迁移时用 `remaining_slots + 有效占用` 回填。

---

## 8. 演示参数（§6.2，待李康召集确认后写死）

| 参数 | 值 | 键名 |
|---|---|---|
| 提前放号天数 | 14 天 | `BOOK_AHEAD_DAYS` |
| 线上退号截止 | 开诊前 2 小时 | `REFUND_DEADLINE_HOURS` |
| 签到窗口 | 开诊前 120 分钟 至 就诊日结束 | `CHECKIN_OPEN_MINUTES` |
| 爽约冻结阈值 | 90 日内 2 次 | `NO_SHOW_LIMIT` |
| 冻结时长 | 7 天 | `FREEZE_DAYS` |
| 激活/重置凭据有效期 | 24 小时 / 15 分钟 | 由韩云倩管理 |

以上参数集中在一处（建议 `hospital/config.py`），**不要散落在路由里**，答辩时便于现场演示改值。

---

## 9. 落地顺序（本文之后）

1. 韩云倩按 §7 出 DDL 与迁移脚本（含旧数据回填），我同步把 §4.2/§4.3 的限号与时间窗实现合并；
2. 孙华为接 §4.4 停诊入口，何欣忆接 §6.2 队列；
3. 我出 A3/A4/A6/A8 的并发脚本与证据（Z6）。

**待确认项**（今晚 20:30 前回复即可）：

- [ ] 核销码“全库唯一”还是“按排班唯一”？
- [ ] `missed` 是独立状态还是 `checked_in` 的子标记？（本文按独立状态写）
- [ ] 复签是否沿用原 `queue_no` 还是发新号？（本文按新队尾号，需何欣忆确认）
- [ ] 停诊时已 `checked_in` 但未接诊的记录，是随停诊取消还是保留候诊？
---

## 10. 实现状态（2026-12-09 更新）

本契约的 Z1–Z5 已落地在 `zhang` 分支，实现与验证记录如下：

| 任务 | 状态 | 位置 |
|---|---|---|
| Z1 契约 | ✅ 本文 | `docs/booking-state-contract.md` |
| Z2 放号窗口与限号 | ✅ 已实现 | `hospital/db.py`：`booking_window_error` / `enforce_booking_limits` |
| Z3 退号重挂与停诊 | ✅ 已实现 | `db.cancel_registration` / `db.suspend_schedule`，路由 `POST /schedules/<id>/suspend` |
| Z4 签到、排号、过号复签 | ✅ 已实现 | `db.check_in` / `db.mark_missed` / `db.recheck`，路由 `POST /registrations/<id>/check-in|missed|recheck` |
| Z5 未到诊结算与冻结 | ✅ 已实现 | `db.settle_no_show` / `db.freeze_status`，CLI `flask --app hospital settle-no-show` |
| Z6 自动化证据 | ✅ 已产出 | `scripts/evidence_booking_concurrency.py` → `docs/tests/evidence/2026-12-09/booking-concurrency.json` |

**A3/A4/A6/A8 实测结果（2026-12-09）**：

`
A3 并发抢最后一个号: 通过（1 成功 / 1 ScheduleUnavailable，余号 0，有效挂号 1）
A4 并发退号只返还一次号源: 通过（1 成功 / 1 RegistrationClosed，余号 4→5）
A6 并发签到只发一个候诊号: 通过（两者拿到同一 queue_no）
A8 未到诊结算幂等: 通过（第二次结算 0 条）
`

**本文第 9 节的四个待确认项，当前按以下口径实现**（组里如另有决定再改）：

- 核销码：**全库唯一**（`uq_registrations_checkin_code`）
- `missed`：**独立状态**，不复位号源
- 复签：**领取新的队尾号**（保留原预约记录）
- 停诊时若存在 `checked_in`：**阻止整场停诊**，由医生处理后再停

**尚未完成**：`pytest` 全量回归在本机因依赖下载受限未能执行，新增用例在
`tests/test_booking_state.py`，需在能联网的环境跑一次 `pytest -q`。
---

## 11. 退号细则与守卫证据（2026-12-09 补充）

### 11.1 退号两条通道

| 通道 | 适用 | 约束 | 失败码 |
|---|---|---|---|
| 窗口代退 `channel="counter"` | 挂号员 | **必须填写原因**（≤200 字，存 `cancel_reason`）；可退当日号；`cancelled_by_reason='counter'` | `REASON_REQUIRED` |
| 患者自助 `channel="online"` | 患者本人 | 开诊前 **2 小时**之前、且**非当日号**；`cancelled_by_reason='user'` | `REFUND_DEADLINE_PASSED` / `SAME_DAY_ONLINE` / `NOT_OWNER` |

- 只有 `booked` 且无病历的挂号可退；`checked_in / completed / no_show / missed` 一律拒绝（`RegistrationClosed`）。
- **停诊取消不计入 7 日退号冷却**（`cancelled_by_reason='suspended'` 被统计排除）。
- 退号写快照（医生/科室/日期/时段），并靠 `effective_patient_id` 生成列允许同一患者**重新预约同一排班**。

### 11.2 停诊与排班守卫

- `schedules.status != 'open'` 时：挂号页不展示，且下单会被 `SCHEDULE_SUSPENDED` 拦截。
- 已有有效挂号的排班：`update_schedule` 抛 `ScheduleLocked`（医生、日期、时段均不可改）。
- 停诊：`suspended` 状态 + 取消 `booked`/`checked_in`、**不返号**；有接诊中记录时整场拒绝。

### 11.3 证据文件

| 文件 | 覆盖 |
|---|---|
| `docs/tests/evidence/2026-12-09/booking-concurrency.json` | A3 抢最后一号、A4 并发退号、A6 并发签到、A8 结算幂等 |
| `docs/tests/evidence/2026-12-09/cancel-rules.json` | 窗口必填原因、当日号、线上截止、停诊不计次、退号后重挂 |
| `docs/tests/evidence/2026-12-09/guards.json` | A5 排班硬锁/停诊不返号、A9 患者跨人退号与医生跨排班操作 |

三套脚本均可重复执行（每次新建患者、自动复用或恢复测试排班），连续运行结果一致。