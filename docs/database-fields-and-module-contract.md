# 数据库字段与模块接口约定

## 表结构

- **`departments` 科室**包含 `id`、唯一的 `name`、`dept_category`（临床、护理、药剂、医技、行政、后勤）和 `status`（`active`、`inactive`）。
- **`staff` 职工**包含 `id`、唯一的 `staff_no`、`name`、唯一的 `id_card`、`department_id`、`staff_category`、`title`、`employment_type`、`status`。岗位取值为 `doctor`、`nurse`、`pharmacist`、`technician`、`administration`、`support`。用工取值为 `established`、`contract`、`resident`、`intern`。状态取值为 `active`、`on_leave`、`departed`。证件号脱敏展示。
- **`doctors` 医生扩展**包含 `id`、唯一外键 `staff_id`、`license_no`、`registration_fee DECIMAL(8,2)`、`can_schedule`。新职工证件号由职工表单采集，由医生管理入口创建的档案可在职工管理补录。
- **`schedules` 排班**包含 `id`、`doctor_id`、`department_id`（执行科室）、`visit_date DATE`、`time_slot`（`AM`、`PM`、`FULL`）和非负的 `remaining_slots`。医生、日期、时段联合唯一。
- **`patients` 患者**包含 `id`、`name` 和唯一的 `identity_number CHAR(18)`。有挂号历史的患者受外键保护。
- **`registrations` 挂号**包含 `id`、`registered_at`、`patient_id`、`schedule_id`、`status`（`booked`、`completed`、`cancelled`）和 `actual_fee DECIMAL(8,2)`。生成列 `effective_patient_id` 支撑有效挂号去重，旧挂号的未知费用为 NULL。取消时保存 `cancelled_doctor_id`、`cancelled_department_id`、`cancelled_visit_date` 和 `cancelled_time_slot`，便于在后续编辑原排班时保留取消记录。
- **`medical_records` 病历**包含 `id`、唯一的 `registration_id`、`diagnosis`、`prescription`、`doctor_id`。录入时绑定登录医生，历史未知接诊人为 NULL。
- **`sys_accounts` 账号**包含 `id`、唯一的 `staff_id` 或 `patient_id`、唯一的 `username`、`password_hash` 和 `role`（`admin`、`registrar`、`doctor`、`patient`）。患者账号仅绑定患者档案，其他账号仅绑定职工档案。登录后每次请求检查绑定和对应的资格。

完整 SQL 类型和约束见 [schema.sql](../sql/schema.sql)。

## 应用入口和角色

- **身份选择与登录**通过 `GET /` 进入。`GET/POST /login/<role>` 展示并校验所选身份，提交 `username`、`password` 和表单 CSRF 令牌。`POST /logout` 清除会话并返回身份选择页。未登录访问受保护页面转入登录页，角色无权访问时返回 403。
- **管理员**访问 `/departments`、`/doctors`、`/staff` 和 `/schedules`。职工列表支持 `category`、`department`、`status` 联合筛选。使用职工编辑页调科。排班列表支持医生 `doctor` 和日期 `date` 查询。新增和编辑提交 `doctor_id`、`visit_date`、`time_slot`，新增另提交 `remaining_slots`。已有有效挂号时编辑基础排班返回 409，`POST /schedules/<id>/slots` 可用 `slot_delta` 调整余号。
- **患者**访问 `/patient/booking` 和 `/patient/registrations`。向 `POST /registrations` 提交排班编号，系统按账号绑定的患者编号挂号。已完成的本人病历通过 `/patient/registrations/<id>/record` 查看，其他患者的挂号返回 404。
- **挂号员**访问 `/booking`、`/patients` 和 `/registrations`，通过 `/patients/<id>/account` 为已有档案开通患者账号。预约页支持 `department`、`doctor`、`schedule` 查询。向 `POST /registrations` 提交 `patient_id`、`schedule`。通过 `POST /registrations/<id>/cancel` 退号。挂号成功或退号成功返回 303，重复预约、无号及退号状态冲突返回 409，目标挂号不存在时退号返回 404。
- **接诊医生**访问 `/records`，支持 `registration` 和 `patient` 搜索。使用 `GET/POST /registrations/<id>/record` 查看和录入诊断、处方。两项都必填，去掉首尾空白后各最多 2000 字。其他医生的挂号返回 404，挂号已取消或已有病历时提交返回 409。

所有修改表单须提交 `csrf_token`。排班查询结果含 `id`（同 `schedule_id`）、`doctor_id`、`doctor_name`、`title`、`department_id`、`department_name`、`visit_date`、`time_slot`、`remaining_slots` 和 `registration_fee`。日期以 MySQL 当天为判断基础。
