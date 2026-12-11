# 数据库字段与模块接口约定

## 表结构

- **`departments` 科室**包含 `id`、唯一的 `name`、`dept_category`（临床、护理、药剂、医技、行政、后勤）和 `status`（`active`、`inactive`）。
- **`staff` 职工**包含 `id`、唯一的 `staff_no`、`name`、唯一的 `id_card`、`department_id`、`staff_category`、`title`、`employment_type`、`status`。岗位取值为 `doctor`、`nurse`、`pharmacist`、`technician`、`administration`、`support`。用工取值为 `established`、`contract`、`resident`、`intern`。状态取值为 `active`、`on_leave`、`departed`。证件号脱敏展示。
- **`doctors` 医生扩展**包含 `id`、唯一外键 `staff_id`、`license_no`、`registration_fee DECIMAL(8,2)`、`can_schedule`。新职工证件号由职工表单采集，由医生管理入口创建的档案可在职工管理补录。
- **`schedules` 排班**包含 `id`、`doctor_id`、`department_id`（执行科室）、`visit_date DATE`、`time_slot`（`AM`、`PM`、`FULL`）和非负的 `remaining_slots`。医生、日期、时段联合唯一。
- **`patients` 患者**包含 `id`、`name` 和唯一的 `identity_number CHAR(18)`。有挂号历史的患者受外键保护。
- **`registrations` 挂号**包含 `id`、`registered_at`、`patient_id`、`schedule_id`、`status` 和 `actual_fee DECIMAL(8,2)`。生成列 `active_booking_flag` 支撑有效挂号去重，旧挂号的未知费用为 NULL。取消时保存原医生、科室、出诊日期和时段，以便追溯。
- **`medical_records` 病历**包含 `id`、唯一的 `registration_id`、`diagnosis`、`prescription`、`doctor_id`。录入时绑定登录医生，历史未知接诊人为 NULL。
- **`sys_accounts` 账号**包含 `id`、唯一的 `staff_id` 或 `patient_id`、唯一的 `username`、`password_hash`、`role`、`account_status` 和 `session_version`。状态为待激活 `pending_activation`、已启用 `active`、已停用 `disabled`，启用时必须有密码哈希。患者账号仅绑定患者档案，其他账号仅绑定职工档案。
- **`account_tokens` 凭据**包含所属账号或患者、`kind`、`selector_digest`、`digest`、`expires_at`、`used_at`、`revoked_at` 和 `failed_attempts`。两段凭据分别保存 SHA-256 摘要。`audit_logs` 保存操作人、对象、业务动作和必要的变更信息。

完整 SQL 类型和约束见 [schema.sql](../sql/schema.sql)。

## 应用入口和角色

- **身份选择与登录**通过 `GET /` 进入。`GET/POST /login/<role>` 展示并校验所选身份，提交 `username`、`password` 和表单 CSRF 令牌。`POST /logout` 清除会话并返回身份选择页。未登录访问受保护页面转入登录页，角色无权访问时返回 403。
- **管理员**访问 `/departments`、`/doctors`、`/staff` 和 `/schedules`。职工列表支持 `category`、`department`、`status` 联合筛选。使用职工编辑页调科。排班列表支持医生 `doctor` 和日期 `date` 查询。新增和编辑提交 `doctor_id`、`visit_date`、`time_slot`，新增另提交 `remaining_slots`。已有有效挂号时编辑基础排班返回 409，`POST /schedules/<id>/slots` 可用 `slot_delta` 调整余号。
- **患者**访问 `/patient/booking` 和 `/patient/registrations`。向 `POST /registrations` 提交排班编号，系统按账号绑定的患者编号挂号。已完成的本人病历通过 `/patient/registrations/<id>/record` 查看，其他患者的挂号返回 404。
- **挂号员**访问 `/booking`、`/patients` 和 `/registrations`，通过 `/patients/<id>/account` 为已有档案开通患者账号。预约页支持 `department`、`doctor`、`schedule` 查询。向 `POST /registrations` 提交 `patient_id`、`schedule`。通过 `POST /registrations/<id>/cancel` 退号。挂号成功或退号成功返回 303，重复预约、无号及退号状态冲突返回 409，目标挂号不存在时退号返回 404。
- **接诊医生**访问 `/records`，支持 `registration` 和 `patient` 搜索。使用 `GET/POST /registrations/<id>/record` 查看和录入诊断、处方。两项都必填，去掉首尾空白后各最多 2000 字。其他医生的挂号返回 404，挂号已取消或已有病历时提交返回 409。

所有修改表单须提交 `csrf_token`。排班查询结果含 `id`（同 `schedule_id`）、`doctor_id`、`doctor_name`、`title`、`department_id`、`department_name`、`visit_date`、`time_slot`、`remaining_slots` 和 `registration_fee`。日期以 MySQL 当天为判断基础。

## 整改 v2.0 公共接口交接

### 登录、激活与审计

- **S2/S3 调用入口**。从 `hospital.auth` 导入以下四个函数。调用方先校验管理员权限，再把保存医生的同一个 `db.transaction()` 字典游标传入。异常在事务外处理，确保医生档案、账号、凭据和审计一起回滚。明文码仅在提交成功后交给领取人。
  - `open_pending_account(cursor, username, "doctor", staff_id=staff_id)` 返回 `(account_id, activation_code)`。适用于保存医生并开通、补开账号。账号初始状态为 `pending_activation`，密码哈希为空。
  - `disable_account(cursor, account_id)` 返回是否有状态变化。设置 `disabled`，递增会话版本并作废旧码。
  - `enable_account(cursor, account_id)` 返回是否有状态变化。有密码哈希的账号恢复 `active`，未设密的账号恢复 `pending_activation`。两种情况都递增版本，待激活账号需重新签发激活码。职工在岗和医生资格仍由登录守卫判断。
  - `reissue_account_credential(cursor, account_id, kind)` 返回新码或 `None`。待激活账号用 `"activate"`，启用账号用 `"reset"`。成功时撤销同类旧码，当场递增 `session_version`。完成激活或重置时再次更新密码和会话版本。
- **统一设密页面**。用 `url_for("auth.activate")` 访问 `/activate`，用 `url_for("auth.reset_password")` 访问 `/reset-password`。两页通过 POST 接收 `csrf_token`、`credential`、`password` 和 `password_confirmation`，成功后返回登录页。发放时把页面地址和明文码分开提供。窗口档案接管需要先核验证明，再走患者模块自己的接管入口。
- 调用 `hospital.account_lifecycle` 的写入方法时传入同一个 `db.transaction()` 的字典游标。账号开通、档案写入、签发凭据与业务审计可在同一事务提交。现有 `hospital.auth.insert_account` 仍用于直接开通，内部自带事务。
- `insert_account(cursor, username, password, role, staff_id=…)` 返回账号 ID。密码传 `None` 创建待激活账号，已有密码时直接启用。患者归属改传 `patient_id`。用户名、职工归属和患者归属都受数据库唯一约束。
- `issue_token(cursor, "activate", account_id=…)` 为待激活账号签发凭据。窗口已核验且尚未绑定账号的患者用 `issue_token(cursor, "activate", patient_id=…)`。`"reset"` 只能用于启用的已有账号。返回凭据或 `None`，成功重发会撤销旧码。发放方完成授权或身份核验后才可调用，凭据只在安全发放时展示。
- `redeem_token(cursor, kind, credential, password)` 成功返回账号 ID，失败返回 `None`。窗口建档接管还需传入**服务端按身份证明校验得出的** `patient_id`，以及用户填写的 `username`。失败后正常提交事务保留错误次数，页面使用 `IDENTITY_ERROR`。绑定出现唯一冲突时回滚并返回同一提示。凭据按 UTC 计时，默认激活 24 小时、重置 15 分钟、连续输错 5 次作废。库中只存凭据各段的 SHA-256 摘要。
- `change_password(cursor, account_id, current_password, new_password)` 返回布尔值。成功改密会更新 `session_version` 并撤销旧码。
- `hospital.audit.write_audit(cursor, action, target_type, target_id, *, reason=None, details=None, actor=None)` 写入 `audit_logs`。默认从请求读取操作人，系统任务记为 `system`，显式操作人用 `(account_id, role)`。原因与详情仅传业务编号、状态、计数和必要原因。凭据、证件号、手机号和病历正文不得写入审计。
- 账号函数自动记录 `account.open`、`account.disable`、`account.enable` 和凭据签发、兑换。S3 修改医生权限时在原事务里记 `staff.permissions.change`，对象类型为 `staff`，对象 ID 用职工 ID，详情记录权限布尔值的变更。`doctors.can_sign_record BOOLEAN NOT NULL DEFAULT TRUE` 为病历签署权，独立于 `doctors.can_schedule`。何欣忆的病历模块读取同一列。
- 业务入口与审计共用事务游标，并在写操作成功后记录一次。停诊使用 `schedule.suspend` 和排班 ID，详情记录取消笔数。解封使用 `patient.unfreeze` 和患者 ID。修订使用 `record.revise` 和病历 ID，详情记录新旧版本号。完整停诊、解封和病历修订操作原因由业务表保存，通用审计仅使用业务原因分类。
- `roles_required` 负责入口角色校验。业务查询与写入仍须按 `g.account["patient_id"]` 或 `g.account["doctor_id"]` 校验目标归属。账号状态、职工在岗状态、排班资格与病历签署权分别判断。演示实例使用同一套角色登录与会话守卫。未核验患者、离线激活及院内管理操作的页面入口由对应模块接入。

### 状态、号源与病历

**S4 排班表单约定**。诊室 `room VARCHAR(80)`，开始及结束 `start_time TIME`、`end_time TIME`，总容量 `total_slots BIGINT`，排班费 `registration_fee DECIMAL(8,2)`，放号及停挂 `release_time DATETIME`、`booking_deadline DATETIME`。新增表单用 `initial_slots` 作为输入名，首次保存时将该值同时写入 `total_slots` 和 `remaining_slots`。容量调整时先锁定排班，按未释放的挂号数计算占用，校验新总容量不低于占用，再同步写入总容量和余号。排班费为空时沿用医生费用。新排班只开放 `AM` 和 `PM`，历史 `FULL` 可维护，同一医生和日期不能新增与全天排班重叠的排班。已有挂号仍占号时，医生、日期、时段、出诊时间和费用由后端锁定。普通退号全部返号后可调整排班，历史挂号继续使用退号快照。

- 停诊由 `POST /schedules/<id>/suspend` 进入，管理员须填写停诊原因。`db.suspend_schedule(schedule_id, actor_id, reason)` 锁排班，有接诊进行时拒绝。其余已挂号、已签到记录同事务取消，标记 `cancelled_by_reason = 'suspended'` 以供退号次数统计排除，不返号，患者从「我的挂号」查看通知。
- 管理员在「预约解封」解除线上预约冻结。解封保存 `unfrozen_at`、`unfrozen_by` 和 `unfreeze_reason`，清除当前冻结截止和累计计数，保留历史未到诊记录。窗口挂号继续受理，爽约自动结算由挂号模块负责。

- `hospital.settings.REGISTRATION_STATUSES` 定义挂号展示状态。兼容工作台分支的 `missed`（已过号）历史记录，数据库另外预留 `pending_pay`。有效态去重包含 `booked`、`checked_in`、`in_consultation`、`completed`、`missed` 和 `pending_pay`，与待诊列表和业务限号的状态区间独立。签到和接诊时间统一使用 `checked_in_at`、`consult_started_at`，原预览版字段通过改名保留。核销码最多 12 个 ASCII 字符，同一排班内唯一。
- 并发挂号、退号和签到，沿用先锁排班、再修改对应挂号的顺序。新增跨排班患者限号操作需要在同一事务串行化该患者的预约请求。候诊号与核销码在同一排班内唯一，预约编号全局唯一。历史预约编号回填为 `LEGACY-<挂号 ID>`，历史记录的核销码、签到与接诊时刻留空。
- `schedules.total_slots = remaining_slots + 未释放的占用笔数`。旧主线的普通取消按已返号回填，分支上已有停诊取消或未到诊标识的记录继续占用号源。此后只有实际返号的事务才设置 `registrations.slot_released = TRUE`。存量 `FULL`、原日期和主键保留，缺失的时段起止和放号时间保持空值，具体默认映射由排班和预约模块统一后填写。
- 病历字段按医生工作台契约统一为 `medical_records.status`、`version` 和 `medical_record_revisions.record_id`、`version`。原预览版对应列原地改名，保留已有状态、版本、修订原因和快照。没有历史版本信息的旧病历为 `confirmed` 第 1 版，未知确认人和确认时间保持空值。患者查询同时校验已完成挂号、本人归属及已确认病历。
- 所有业务参数从 `hospital.settings.rule(key)` 读取。可用 JSON 环境变量 `FLASK_HOSPITAL_RULES` 单独覆盖演示配置。当前默认爽约宽限期 30 分钟，退号配置采用开诊前小时数表达；演示值和规则边界由联调确认。

### 迁移验收

在旧库逻辑备份恢复出的独立副本中执行 `flask --app hospital init-db` 两次。迁移演练使用不带 `--seed` 的命令，以免演示数据影响行数对账。使用 [verify_workflow_migration.sql](../sql/verify_workflow_migration.sql) 核对账号归属、行数、状态和余号。再用另一副本验证原备份能恢复、原账号能登录，核对未完成挂号状态和历史病历。共享库升级前应以该库的实际备份重新执行相同对账。

### 12 月 9 日验证记录

- 使用 MySQL 8.0.46 的独立实例，以 `bb0874e` 的旧版 SQL 和模拟数据创建源库，并补入旧管理员和三种历史挂号状态。对源库做逻辑备份，两次从备份恢复分别用于候选迁移和原版恢复验证。
- 同一迁移副本连续升级两次均成功。无孤儿账号，8 张核心表的原字段逐行一致，`booked`、`completed`、`cancelled` 各 1 条，排班余号与未释放占用对账无差异。旧管理员登录成功，原病历保持已确认第 1 版，缺失的签到、接诊与病历确认时间保留为空。另一副本恢复后与旧库快照一致。
- 全量 pytest 106 项通过。挂号、病历、科室与医生三个 HTTP 冒烟脚本通过。验证了激活码并发仅消费一次、重发和超限作废、重置及离职后旧会话失效、患者归属与敏感信息保护，以及退号和病历确认审计。
- 共享库的实际备份对账及新增页面上的 A1/A9 联调仍待进行。停诊、解封和病历修订调用现有审计接口后，随对应模块验收留痕。
- 同步远端 `6fffcc4` 后，患者模块统一使用 `phone_number` 和 `verification_status`。线上开户在原事务中写入公共账号审计，窗口核验成功同事务留痕。组合版本 110 项 pytest 全部通过。对远端旧版和本地整改预览版的独立样库分别迁移两次，已验证联系方式和待核验状态保留。

### 12 月 11 日复验记录

- **H5 / A10 副本演练**。在独立 MySQL 8.0.46 实例，分别用原主线 `6fffcc4`、整改预览版 `dff949b` 和医生工作台分支 `a064f3a` 的结构建立模拟旧库。每套执行一次逻辑备份，恢复到两个独立副本。其中一个连续执行两次 `init-db`，另一个验证原备份能恢复。
- **四项对账**。三套数据库连续两次均为零孤儿账号、八张核心表行数一致、挂号状态分布一致、零号源差异。主线和预览版各保留 1 笔 `booked`、1 笔 `completed`、1 笔 `cancelled`，医生工作台库另保留 1 笔停诊取消和 1 笔 `missed`。三套的管理员、医生和患者均能用旧密码登录。原联系方式、待核验状态、历史退号快照、病历版本和修订快照均通过核对。
- **H6 / A1 与 A9 主线回归**。112 项主测试通过，另有 52 项科室、医生测试和 4 个子测试通过。科室与医生维护、挂号退号、病历三个 HTTP 冒烟脚本均通过。覆盖凭据过期、并发消费一次、停用后的两个浏览器会话失效、四角色与对象归属、证件和手机号脱敏、未确认病历查询，以及开户、退号、病历确认的审计操作人与脱敏内容。
- **S2/S3 公共接口补验**。新增三条回归用例后，115 项主测试全部通过。验证保存医生、开通账号、签发与审计随调用方一起回滚。验证重发和重置码签发使旧会话失效、失效码不能重放，以及待激活和已有密码两类账号的恢复路径。
- **团队联调待验**。将共享库实际备份恢复到隔离环境后，按同一流程复核 A10。医生开通页面和停诊、解封、病历修订入口上线后，在同一候选版本复核 A1/A9 对应页面与通用审计记录。

### S2–S5 管理端验收

- 两个医生会话均可在一次性激活后登录，管理员停用账号后两个会话立即退出。重复账号名会回滚医生档案，补开账号只能成功一次。禁用独立排班及休假后仍能读取授权历史，权限和在职状态的变更写入审计。
- 排班验收覆盖禁止新建全天排班、排班费快照、伪造核心字段被拦截、容量不得低于占用。停诊有接诊进行时返回冲突，等待患者被取消挂号并收到各自的通知，余号不变。解封恢复患者线上挂号并保留历史未到诊记录。
- 这六条端到端回归位于 [test_admin_doctors_and_schedules.py](../tests/test_admin_doctors_and_schedules.py)。旧主线结构在隔离 MySQL 上连续升级两次，已有冻结截止和次数保持一致。
