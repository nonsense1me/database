# 医生工作台与电子病历接口约定（v2.0 · Q1–Q5）

- 版本：v1.0（2026-12-10）
- 负责人：何欣忆（医生工作台、接诊与电子病历）
- 基线分支：`origin/zhang`（已包含 main 的全部提交）
- 上游依据：《医院挂号系统业务流程整改方案 v2.0》§7.1 分工、§8.1 验收 A6/A7/A9

> 本文是 Q1 的交付物：向韩云倩登记本模块需要的新字段（DDL 由韩云倩统一收口），
> 向张凌昊确认队列/过号/复签的调用口径，向孙华为确认病历签署权字段名。

---

## 1. 与张凌昊的队列约定（已按其契约实现）

`docs/booking-state-contract.md` §6.2 的四条口径全部按现实现落地：

| 约定 | 本模块实现 |
| --- | --- |
| 队列排序 `queue_no ASC` | `db.list_doctor_queue` 按 `queue_no` 升序；`missed` 单独排在队尾之后，不阻塞后续 |
| 医生只能操作本人排班 | 所有写路径先锁 `schedules` 再锁 `registrations`，并校验 `schedules.doctor_id = 当前医生` |
| 过号不堵队、复签拿新号 | 直接调用 `db.mark_missed` / `db.recheck`，不自行改状态 |
| 接诊并发只一次有效 | `db.start_consultation` 用 `UPDATE ... WHERE consult_started_at IS NULL` 判断 `rowcount = 1` |

本模块新增两个动作，不改变六态状态机：

- `POST /registrations/<id>/start-consultation`：写 `consult_started_at` 与 `confirm_doctor_id`，`status` 仍为 `checked_in`。
- `POST /registrations/<id>/return-to-queue`：清空上述两列，`status` 仍为 `checked_in`，病历确认前可退回。

> 停诊判定请保持现状：`checked_in` 即视为接诊中并阻止整场停诊。本模块不拆 `in_consultation` 状态，
> 避免与六态契约冲突；若组内决定拆状态，我再同步调整并记录。

## 2. 与孙华为确认的签署权字段

采用 **`doctors.can_sign_record BOOLEAN NOT NULL DEFAULT TRUE`**（即群里建议的字段名）。

- `can_sign_record = 0`、`staff.status != 'active'`、规培生/实习生三种情况一律不能录入、确认或修订病历；
- 只禁用病历签署权、不影响排班资格的医生，仍可查看历史病历；
- 孙华为的管理页面在「四维权限」里维护该字段，本模块只读。

## 3. 交给韩云倩收口的 DDL

以下改动已写入 `sql/schema.sql`，并在 `hospital/migration.py` 增加带列标记、可重复执行的升级步骤（旧库升级后旧病历全部视为 `confirmed` v1）：

```sql
-- doctors
ADD can_sign_record BOOLEAN NOT NULL DEFAULT TRUE;

-- registrations
ADD consult_started_at DATETIME NULL;

-- medical_records
ADD status ENUM('draft','confirmed') NOT NULL DEFAULT 'confirmed',
ADD version INT UNSIGNED NOT NULL DEFAULT 1,
ADD confirmed_at DATETIME NULL,
ADD confirmed_by INT UNSIGNED NULL,
ADD revision_reason VARCHAR(200) NULL,
ADD created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
ADD updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP;

-- 新表：被修订版本的不可变快照
CREATE TABLE medical_record_revisions (
    id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    record_id INT UNSIGNED NOT NULL,
    version INT UNSIGNED NOT NULL,
    diagnosis TEXT NOT NULL,
    prescription TEXT NOT NULL,
    revised_by INT UNSIGNED NULL,
    revised_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reason VARCHAR(200) NOT NULL,
    UNIQUE KEY uq_medical_record_revisions (record_id, version),
    FOREIGN KEY (record_id) REFERENCES medical_records(id) ON DELETE CASCADE
);
```

`medical_records.registration_id` 的唯一约束保持不变，仍是「一条挂号最多一份病历」的硬保证。
撤销修订只能新增新版本，不改旧快照。

## 4. 病历状态与可见性

| 状态 | 谁可见 | 是否关闭挂号 |
| --- | --- | --- |
| `draft` | 仅责任医生；可反复暂存修改 | 否，`registrations.status` 保持 `booked`/`checked_in` |
| `confirmed` | 患者可查最新版；医生可带原因修订 | 是，与 `registrations.status = 'completed'` 同事务 |

- `POST /registrations/<id>/record` 的 `action`：`save_draft` / `confirm` / `revise`；缺省为 `confirm`，兼容原有冒烟脚本。
- 修订事务顺序：锁当前病历行 → 写旧版本快照 → 更新正文并 `version + 1`；原因必填，最长 200 字。
- 患者端 `portal.record` 使用 `get_medical_record(..., confirmed_only=True)`，草稿在查询层就被过滤，不靠模板隐藏。

## 5. A7 / A9 演示步骤（周五 11:00）

**A7 接诊回退、确认与修订留痕**

1. 医生登录 → 工作台「开始接诊」→ 打开病历页 → 「暂存草稿」；此时患者端查询该挂号显示 404。
2. 工作台「退回候诊」，队列中该患者仍存在、`接诊中` 标记消失。
3. 再次接诊 → 「确认病历」；挂号状态变 `completed`，患者端可见第 1 版。
4. 填写原因修订 → 患者端显示第 2 版与修订标识，医生页「修订历史」能看到第 1 版原文与原因。

**A9 越权与脱敏**

- 医生 A 打开医生 B 排班下的挂号，返回 404；
- 患者 A 查询患者 B 的病历，返回 404；
- 关掉 `can_sign_record` 后，医生录入返回 403 且库中无病历；
- 队列与病历页的患者证件号只显示后四位。

## 6. 自动化证据

`tests/test_doctor_workbench.py` 新增 9 条用例：队列隔离、接诊并发、退回候诊、草稿/确认、草稿对患者不可见、修订快照、修订原因必填、签署权撤销、跨医生越权。

需在配置了 `MYSQL_PASSWORD` 且具备 `hospital_registration_test` 权限的环境执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_doctor_workbench.py
```
