# 医院预约挂号系统数据库设计说明书

负责人为韩云倩，负责数据库和排班模块。本说明对应仓库中的 MySQL 建表与初始化脚本、Flask 排班入口及挂号扣号事务。

## 1. 实体关系

```mermaid
erDiagram
    departments ||--o{ doctors : 包含
    doctors ||--o{ schedules : 出诊
    schedules ||--o{ registrations : 接收
    patients ||--o{ registrations : 提交
    registrations ||--o| medical_records : 对应
```

患者和排班之间的多对多关系通过挂号表实现。挂号只保存 `schedule_id` 和 `patient_id`，科室、医生和出诊日期从排班关联查询取得。病历只保存 `registration_id`，同一挂号最多对应一份病历。

## 2. 逻辑结构与约束

六张表均使用 InnoDB 和 `utf8mb4`。每张表的 `id` 均为 `INT UNSIGNED AUTO_INCREMENT` 主键。外键均为 `INT UNSIGNED NOT NULL`，引用目标表的 `id`。其余业务列也均为非空。

| 表 | 业务列 | 唯一约束、索引和检查 |
| --- | --- | --- |
| `departments` 科室 | `name VARCHAR(60)` | `uq_departments_name` 保证科室名称唯一 |
| `doctors` 医生 | `name VARCHAR(60)`、`title VARCHAR(60)`、`department_id` | `fk_doctors_department` 引用 `departments` |
| `schedules` 排班 | `visit_date DATE`、`remaining_slots INT`、`doctor_id` | `fk_schedules_doctor` 引用 `doctors`。`uq_schedules_doctor_date` 保证一位医生一天一条排班。`ck_schedules_nonnegative` 禁止负余号。`ix_schedules_visit_date` 支持按日期查询 |
| `patients` 患者 | `name VARCHAR(60)`、`identity_number CHAR(18)` | `uq_patients_identity_number` 保证证件号唯一。证件号使用 `ascii_bin` |
| `registrations` 挂号 | `registered_at DATETIME` 默认为 `CURRENT_TIMESTAMP`、`status ENUM('booked','completed')` 默认为 `booked`、`patient_id`、`schedule_id` | 两个外键分别引用 `patients` 和 `schedules`。`uq_registrations_patient_schedule` 禁止同一患者重复预约同一排班 |
| `medical_records` 病历 | `diagnosis TEXT`、`prescription TEXT`、`registration_id` | `fk_medical_records_registration` 引用 `registrations`。`uq_medical_records_registration` 保证每条挂号最多一份病历 |

外键采用 MySQL 默认的限制行为，直接删除被引用的数据会失败。挂号表的唯一键支持按患者查找和重复预约检查。InnoDB 会为缺少适用索引的外键列建立所需索引。完整约束名称见 [schema.sql](../sql/schema.sql)。

## 3. 排班规则和联调入口

- `GET /schedules` 按医生编号 `doctor` 和出诊日期 `date` 查询，可查历史排班。`POST /schedules` 接收 `doctor_id`、`visit_date` 和 `remaining_slots`，新增时允许零余号。
- `GET /schedules/<id>/edit` 展示排班详情。向同一路径提交 `doctor_id` 和 `visit_date` 可更新出诊安排。排班编号及余号保留。当前版本允许编辑已有挂号的排班，关联挂号随该排班展示修改后的医生和日期。
- `POST /schedules/<id>/slots` 接收非零整数 `slot_delta`。数据库在更新时读取该行的当前余号，正值加号，负值减号。结果必须在 `0` 到 `2,147,483,647` 之间。
- 挂号首页和排班管理共用 `db.list_schedules()`。接口返回 `schedule_id`、`visit_date`、`remaining_slots`、`doctor_id`、`doctor_name`、`title`、`department_id` 和 `department_name`。模板使用的 `id` 与 `schedule_id` 对应同一条排班。挂号页按科室和医生筛选，只列数据库当天及之后的排班。余号为零时显示「已约满」。

## 4. 事务与并发

挂号入口 `POST /registrations` 在同一事务内执行两个写操作。首先按排班编号执行条件更新，只有排班未过期且余号大于零时才扣减一号。随后插入挂号记录。两步都成功才提交。插入因患者不存在或重复预约等原因失败时，事务回滚，恢复那次临时扣减。

同一排班的挂号和余号调整都会锁定 `schedules` 中的同一行。一方完成事务后，另一方基于当前值判断其更新条件。因此两个患者同时抢最后一个号时，只会新增一条挂号，并将余号减到零。若一次减号操作与挂号竞争同一个余号，也只有一方能成功。

## 5. 建库与演示数据

所需版本为 MySQL 8.0.16+，项目账号和授权步骤见 [README](../README.md#本地启动)。在仓库根目录使用同一个项目数据库配置执行：

```powershell
.\.venv\Scripts\python.exe -m flask --app hospital init-db
.\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
```

第一条命令执行 `schema.sql`，使用 `CREATE TABLE IF NOT EXISTS` 按外键依赖顺序建六张表。第二条命令在建表后执行 [seed.sql](../sql/seed.sql)，在一个事务中导入模拟科室、医生、患者、排班及一条历史挂号和病历。当前和未来的模拟排班按数据库导入当天生成。

模拟数据按科室名称、医生姓名与科室、患者模拟证件号以及医生和日期定位记录。若同一科室已有同名医生，取编号最小的一条。外键引用查询出的实际编号。同一天重复导入时已有排班的余号保留，已有病历内容保留。答辩前若此前已用掉最后一号，可从排班管理新增一条初始余号为 1 的演示排班。

## 6. 验证与答辩演示

1. 在 MySQL 执行 `SHOW TABLES;`，再用 `SHOW CREATE TABLE schedules;`、`SHOW CREATE TABLE registrations;` 和 `SHOW CREATE TABLE medical_records;` 展示外键、唯一键和非负检查。
2. 在「排班管理」新增一条出诊日在今天或以后的排班，初始余号为 1。用医生和日期筛选该排班，再从「预约挂号」首页找到它。分别在两个浏览器会话中选择不同模拟患者后提交。应只成功一次，刷新管理页后余号为 0。
3. 在另一条至少有 2 个余号的排班上，为同一患者提交两次。第一次成功，第二次提示已预约过。刷新「排班管理」后，余号仅减少 1。可用以下查询核对排班和挂号数，将 `42` 换成演示排班编号。

   ```sql
   SELECT s.id, s.remaining_slots, COUNT(r.id) AS registrations
   FROM schedules AS s
   LEFT JOIN registrations AS r ON r.schedule_id = s.id
   WHERE s.id = 42
   GROUP BY s.id, s.remaining_slots;
   ```

4. 对已约满的排班增加 2 个号，再到挂号首页验证显示「余 2 号」。回到管理页尝试减少 3 个号，系统应拒绝，余号保持 2。

自动化重现见 [排班和并发挂号测试](../tests/test_schedule_management.py)及[数据库初始化测试](../tests/test_database_initialization.py)。配置独立测试库后，执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/test_schedule_management.py tests/test_database_initialization.py
```

### 2026-12-08 演示实测记录

在独立的 MySQL 8.0.46 实例中连续执行两次 Windows 首次初始化任务。两次均成功，挂号首页和排班管理页均返回 HTTP 200。项目完整测试共 85 项，全部通过，包括同一患者重复预约和无效患者导致插入失败时的扣号回滚。

另建空测试库，导入演示数据后执行 `SHOW TABLES`，得到第 2 节列出的六张表。从 `information_schema.TABLE_CONSTRAINTS` 查到排班表的主键、医生外键、医生与日期唯一约束、余号非负检查各一项。

在该库选中余号为 1 的排班（本次编号为 3），两个独立 Flask 会话分别选择不同患者，同时提交挂号。一个请求返回 HTTP 303，另一个返回 HTTP 409。按排班编号复查数据库，余号为 0，关联挂号数为 1。重新演示时使用现场查询到的排班编号。

联调交付给挂号模块的查询为 `db.list_schedules(department_id, doctor_id)`。字段见第 3 节；`test_schedule_fields_for_registration_module` 实际核对了科室和医生筛选结果，以及挂号页使用的排班编号、日期和余号。
