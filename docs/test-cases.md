# 病历模块与系统测试用例清单

- 版本：v1.2
- 日期：2026-12-01（初版）、2026-12-05（患者管理）、2026-12-09（职工与挂号升级）
- 设计人：小何（系统测试员）
- 依据：[病历模块字段确认与接口设计](medical-record-module-design.md)、[数据库字段与模块接口约定](database-fields-and-module-contract.md)
- 自动化：`tests/` 目录，pytest 执行；用例函数名与下表"自动化用例"列一一对应
- 原版病历与系统用例：34 条（REC 16、VIEW 4、QRY 6、ONE 3、SYS 5），由 50 个 pytest 测试函数实现；
  参数化用例（如非法挂号单号 4 种取值）在报告中按一个用例统计，执行记录按函数逐个统计

## 1. 约定

| 项目 | 说明 |
| --- | --- |
| 用例编号 | `TC-模块-序号`，模块取值：`REC` 病历录入、`VIEW` 病历查看、`QRY` 病历查询、`ONE` 一一对应、`SYS` 系统流程 |
| 优先级 | P0 阻塞主流程；P1 主要功能；P2 边界与提示 |
| 结果 | 未执行 / 通过 / 失败 / 阻塞，执行结果记录在[测试报告](test-report.docx) |
| 测试数据 | 每个用例前重建固定数据：3 科室、4 医生、3 患者、职工账号和若干排班；不依赖 `sql/seed.sql` 的日期 |
| 环境 | 独立测试库 `hospital_registration_test`，端口由 `MYSQL_PORT` 设置 |

## 2. 病历录入（REC）

| 编号 | 优先级 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 自动化用例 |
| --- | --- | --- | --- | --- | --- | --- |
| TC-REC-01 | P0 | 正常录入病历 | 存在 1 条 `booked` 挂号 | 打开病历页，填写诊断结果"急性支气管炎"、处方"阿莫西林 0.5g 每日三次"，提交 | `303` 跳回病历页；提示"病历录入成功"；`medical_records` 新增 1 条，`registration_id` 正确 | `test_create_record_success` |
| TC-REC-02 | P0 | 录入后挂号状态更新 | 同 TC-REC-01 | 录入后查询 `registrations.status` | 由 `booked` 变为 `completed` | `test_create_record_marks_registration_completed` |
| TC-REC-03 | P0 | 重复录入被拒绝 | 该挂号已有病历 | 再次打开病历页并提交 | `409`；提示"已录入过病历"；`medical_records` 仍为 1 条；挂号状态不变 | `test_duplicate_record_rejected` |
| TC-REC-04 | P1 | 诊断结果为空 | 无病历的挂号 | 诊断留空，处方正常，提交 | `400`；提示"请填写诊断结果"；不写库 | `test_empty_diagnosis_rejected` |
| TC-REC-05 | P1 | 处方为空 | 同上 | 诊断正常，处方留空，提交 | `400`；提示"请填写处方"；不写库 | `test_empty_prescription_rejected` |
| TC-REC-06 | P1 | 只有空白的输入 | 同上 | 诊断填 3 个空格、处方填换行，提交 | `400`；两个字段都提示；不写库 | `test_whitespace_only_rejected` |
| TC-REC-07 | P2 | 超出长度上限 | 同上 | 诊断填 2001 个字符，提交 | `400`；提示不能超过 2000 字；不写库 | `test_too_long_diagnosis_rejected` |
| TC-REC-08 | P2 | 长度上限边界 | 同上 | 诊断、处方各填 2000 个字符，提交 | `303`，正常入库 | `test_max_length_accepted` |
| TC-REC-09 | P1 | 首尾空白被清理 | 同上 | 诊断填"  复诊  "，处方填"  多喝水  "，提交 | 入库值为"复诊""多喝水"（无首尾空白） | `test_values_are_stripped` |
| TC-REC-10 | P1 | 换行内容保留 | 同上 | 处方填写两行文本，提交后查看 | 页面保留两行结构，内容与录入一致 | `test_multiline_prescription_preserved` |
| TC-REC-11 | P2 | 特殊字符被转义 | 同上 | 诊断填 `<script>alert(1)</script>`，提交后查看 | 页面显示原文，源码中为 `&lt;script&gt;`，不执行脚本 | `test_html_is_escaped` |
| TC-REC-12 | P0 | CSRF 缺失 | 已有挂号 | 不带 `csrf_token` 直接 POST | `403`；不写库 | `test_missing_csrf_rejected` |
| TC-REC-13 | P0 | CSRF 错误 | 已有挂号 | 带错误的 `csrf_token` POST | `403`；不写库 | `test_wrong_csrf_rejected` |
| TC-REC-14 | P1 | 挂号单不存在 | 数据库中没有该 ID | 打开 `/registrations/999999/record` | `404`；提示挂号单不存在 | `test_unknown_registration_returns_404` |
| TC-REC-15 | P2 | 挂号单号非法 | — | 分别访问 `0`、`-1`、`abc`、`4294967296` | 全部 `404`，不出现 500 | `test_invalid_registration_id_returns_404` |
| TC-REC-16 | P1 | 录入失败整体回滚 | 无病历的挂号 | 直接调用数据层，制造"挂号不存在"的写入 | 抛出异常且无残留病历；可重复执行 | `test_create_record_rolls_back_on_missing_registration` |

## 3. 病历查看（VIEW）

| 编号 | 优先级 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 自动化用例 |
| --- | --- | --- | --- | --- | --- | --- |
| TC-VIEW-01 | P0 | 已有病历时显示内容 | 该挂号已有病历 | 打开病历页 | 显示病历编号、诊断结果、处方，不再显示录入表单 | `test_view_existing_record` |
| TC-VIEW-02 | P0 | 无病历时显示表单 | 该挂号无病历 | 打开病历页 | 显示录入表单，含两个输入框和提交按钮 | `test_form_for_registration_without_record` |
| TC-VIEW-03 | P1 | 展示挂号上下文 | 该挂号有患者、医生、科室、日期 | 打开病历页 | 显示挂号单号、患者姓名、科室、医生、出诊日期 | `test_record_page_shows_registration_context` |
| TC-VIEW-04 | P1 | 证件号脱敏（合并患者管理后补） | 患者证件号为 18 位或异常长度 | 打开该挂号单的病历页 | 页面只显示 `**************` + 后四位；异常长度显示全 `*`；原文不出现 | `test_record_page_masks_patient_identity` |

## 4. 病历查询（QRY）

| 编号 | 优先级 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 自动化用例 |
| --- | --- | --- | --- | --- | --- | --- |
| TC-QRY-01 | P1 | 按挂号单号查询 | 库中有多条病历 | `GET /records?registration=<单号>` | 只返回该单号的病历 | `test_query_by_registration_id` |
| TC-QRY-02 | P1 | 按患者姓名模糊查询 | 库中有同名/相似患者 | `GET /records?patient=测试` | 返回姓名包含"测试"的病历 | `test_query_by_patient_name` |
| TC-QRY-03 | P2 | 组合查询 | 同上 | 同时给出单号和姓名，且不相符 | 返回空结果（取交集） | `test_query_combines_filters` |
| TC-QRY-04 | P2 | 无匹配结果 | — | 查询不存在的患者姓名 | 显示"没有符合条件的病历"，页面不报错 | `test_query_without_match_shows_empty_state` |
| TC-QRY-05 | P2 | 通配符按字面匹配 | 患者姓名含 `%` | `GET /records?patient=%` | 只匹配姓名里真的含 `%` 的记录，不返回全部 | `test_query_escapes_wildcards` |
| TC-QRY-06 | P1 | 待录入列表 | 有 2 条无病历挂号、1 条有病历挂号 | 打开 `/records` | 待录入列表只出现 2 条无病历挂号 | `test_pending_list_only_without_record` |

## 5. 一一对应（ONE）

| 编号 | 优先级 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 自动化用例 |
| --- | --- | --- | --- | --- | --- | --- |
| TC-ONE-01 | P0 | 数据库唯一约束 | — | 绕过页面，直接对同一 `registration_id` 插入两条病历 | 第二条报 `ER_DUP_ENTRY`，库中仍 1 条 | `test_unique_constraint_blocks_second_record` |
| TC-ONE-02 | P0 | 并发同时提交 | 无病历的挂号 | 两个线程同时提交不同内容 | 只有 1 条成功，另 1 条收到 `409`；库中 1 条 | `test_concurrent_submissions_keep_single_record` |
| TC-ONE-03 | P0 | 数据层重复调用 | 已有病历 | 直接调用 `db.create_medical_record` 两次 | 第二次抛 `DuplicateMedicalRecord`，不产生第 2 条 | `test_data_layer_duplicate_detected` |

## 6. 系统流程（SYS）

| 编号 | 优先级 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 自动化用例 |
| --- | --- | --- | --- | --- | --- | --- |
| TC-SYS-01 | P0 | 挂号 → 病历 → 查看 | 有号排班、无预约患者 | 挂号页筛选并挂号，拿到挂号单号，再录入病历，再打开病历页 | 全程无报错；病历关联正确单号；挂号状态 `completed` | `test_end_to_end_booking_then_record` |
| TC-SYS-02 | P1 | 病历录入不影响余号 | 同上 | 记录挂号前后余号，录入病历后再查 | 挂号时余号减 1，录入病历后余号不再变化 | `test_record_does_not_change_remaining_slots` |
| TC-SYS-03 | P1 | 挂号页回归 | 八张表可用 | 打开 `/`，按科室筛选 | 页面 200，排班列表按筛选显示 | `test_booking_page_regression` |
| TC-SYS-04 | P2 | 导航可达 | 应用启动 | 从挂号页点"病历管理" | 进入 `/records`，两个页面互相可达 | `test_navigation_between_pages` |
| TC-SYS-05 | P1 | 新挂号进入待录入列表 | 存在 1 条无病历挂号 | 打开 `/records` | 待录入列表出现该挂号单，并带"录入病历"链接 | `test_pending_record_appears_after_booking` |

## 7. 职工、权限与挂号升级

- **TC-UP-01 排班锁定**。挂号后重开排班页，医生、日期、时段禁用。提交旧表单或修改后的表单返回 409，排班字段和余号保持原值。见 `test_edit_schedule_locks_details_after_booking`。
- **TC-UP-02 并发退号与费用快照**。两个挂号员会话同时退同一单，返回 303 和 409，余号只加 1。调整医生费用后，原单仍保留旧金额，重新挂号记录新金额。全部取消后可修改原排班，退号记录仍显示原医生与时间。见 `test_double_cancellation_restores_once_and_preserves_fee`。
- **TC-UP-03 病历限制**。有病历或已就诊的挂号无法退号，接诊医生写入病历外键。见 `test_cancellation_rejects_recorded_visits` 和 `test_cancellation_racing_with_consultation_has_one_winner`。
- **TC-UP-04 非医生和规培生**。手工提交两类职工对应的排班请求，均返回 400。同一医生不同半天可以排班，同一时段重复提交返回 409。见 `test_non_doctors_and_residents_are_rejected_by_schedule_post`。
- **TC-UP-05 登录与隔离**。未登录跳转，密码错误返回 401，角色错误返回 403。直接查询其他医生的挂号详情返回 404。见 `test_login_access_and_doctor_visibility`。
- **TC-UP-06 调科保护**。调科后既有挂号仍显示排班原科室，原科室排班退出预约候选。见 `test_staff_transfer_preserves_the_scheduled_department`。
- **TC-UP-07 初始化验证**。在独立库导入六表旧版与模拟数据，两次运行升级，核对原主键、原病历、旧余号及八表结构。新库重复导入确认模拟数据定位和余号幂等，见 `test_reimport_preserves_existing_data_and_resolves_demo_foreign_keys`。

## 8. 身份入口和患者自助预约

- 首页显示四种身份。选错入口时返回 401。职工登录后进入所选岗位的业务首页，退出后返回身份选择页。
- 挂号员为已建档患者开通账号。用户名和档案绑定均防止重复；已绑定账号的档案受外键保护。
- 患者预约表单显示本人，篡改患者编号返回 403 且余号不变。患者只能看到本人的挂号和已完成病历，访问其他患者的病历返回 404。

自动化覆盖见 [test_identity_entrance.py](../tests/test_identity_entrance.py)。

## 9. 需求覆盖对照

| 需求 / 验收点 | 对应用例 |
| --- | --- |
| 按挂号单录入病历（第 2 周任务） | TC-REC-01、TC-REC-09、TC-REC-10 |
| 病历查看（第 3 周任务） | TC-VIEW-01 ~ 03、TC-QRY-01 ~ 06 |
| 一条挂号最多一份病历（验收标准 5） | TC-REC-03、TC-ONE-01 ~ 03 |
| 挂号状态随就诊完成（合同 2.5） | TC-REC-02、TC-SYS-01 |
| 号源扣减不受病历影响（验收标准 5） | TC-SYS-02 |
| 输入校验与错误提示（验收标准 2） | TC-REC-04 ~ 08、TC-REC-12 ~ 15 |
| 挂号流程回归（不破坏他人模块） | TC-SYS-03、TC-SYS-04 |
| 挂号到病历的交接（合同 2.5 的 registration_id） | TC-SYS-01、TC-SYS-05 |
## 10. v2.0 医生工作台与病历生命周期（Q1–Q5）

新增自动化用例见 [test_doctor_workbench.py](../tests/test_doctor_workbench.py)，接口与字段约定见 [doctor-workbench-contract.md](doctor-workbench-contract.md)。

| 用例 | 优先级 | 场景 | 步骤 | 通过标准 |
| --- | --- | --- | --- | --- |
| TC-WB-01 | P1 | 候诊队列隔离 | 医生 1 登录打开 `/records`，库中同时有医生 1、医生 2 的已签到挂号 | 只显示本人排班患者，按 queue_no 升序 |
| TC-WB-02 | P1 | 接诊并发 | 同一已签到挂号连续调用开始接诊两次 | 第一次成功，第二次 409，队列中保持一个接诊中标记 |
| TC-WB-03 | P1 | 退回候诊 | 开始接诊后点击「退回候诊」 | status 仍为 checked_in，consult_started_at 与 confirm_doctor_id 清空 |
| TC-WB-04 | P1 | 草稿与确认 | 暂存草稿 → 查询库 → 确认病历 | 草稿阶段挂号未完成；确认后病历 confirmed、挂号 completed，同事务 |
| TC-WB-05 | P1 | 草稿隐私 | 患者查询接口读取仅有草稿的挂号 | 返回空，草稿对患者不可见 |
| TC-WB-06 | P1 | 修订留痕 | 确认后填原因修订 | 版本递增，旧正文与原因写入 `medical_record_revisions`，患者看最新版 |
| TC-WB-07 | P2 | 修订原因必填 | 空原因提交修订 | 拒绝，版本不变 |
| TC-WB-08 | P1 | 签署权撤销 | 置 `can_sign_record=0` 后录入病历 | 403，库中无病历 |
| TC-WB-09 | P1 | 跨医生越权 | 医生 1 访问医生 2 排班下的挂号病历页 | 404，无敏感字段泄露 |
