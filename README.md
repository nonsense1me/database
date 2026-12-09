# 医院挂号系统

数据库课程项目，使用 Flask、MySQL 和 InnoDB。系统支持维护科室和医生、维护排班和余号，新增、查询和编辑模拟患者，删除尚无挂号记录的患者，以及按排班挂号、按挂号单录入和查询病历。每条挂号最多关联一份病历。患者管理页和病历详情均对证件号脱敏。

## 本地启动

需要 Python 3.10+ 和 MySQL 8.0.16+。以下命令在仓库根目录运行。

Windows 上也可以用 VS Code 打开仓库根目录。启动本机 MySQL，按下方第 2 步的前两条命令创建虚拟环境并安装依赖，然后从「终端 → 运行任务」选择「医院挂号系统：首次初始化数据库」。按提示输入本机 MySQL 管理员密码并设置应用账号密码（账号已存在时输入原密码）。看到「数据库已就绪」后，按 F5 并输入应用账号密码即可启动。

1. 用 MySQL 管理账号打开客户端（例如 `mysql -u root -p`），创建项目专用数据库和本地账号。将示例密码换为自己的密码。

   ```sql
   CREATE DATABASE IF NOT EXISTS hospital_registration CHARACTER SET utf8mb4;
   CREATE USER 'hospital_app'@'127.0.0.1' IDENTIFIED BY 'replace-with-your-password';
   GRANT CREATE, REFERENCES, SELECT, INSERT, UPDATE
       ON hospital_registration.* TO 'hospital_app'@'127.0.0.1';
   ```

2. 在 PowerShell 安装依赖，设置密码，创建六张表并导入模拟数据。

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   $env:MYSQL_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'MySQL 应用账号密码' -AsSecureString)).Password
   .\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
   ```

   macOS/Linux 可使用 `python3 -m venv .venv` 和 `.venv/bin/python`，在 Bash 中通过 `read -rsp 'MySQL password: ' MYSQL_PASSWORD` 和 `export MYSQL_PASSWORD` 设置密码。

3. 建表后，在 MySQL 管理员客户端执行以下授权，启用患者删除功能。已有项目库可直接执行。

   ```sql
   GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'127.0.0.1';
   ```

4. 回到第 2 步使用的 PowerShell 终端，运行 `.\.venv\Scripts\python.exe -m flask --app hospital run`。打开 [本地挂号页](http://127.0.0.1:5000)，选排班和模拟患者后提交，页面会显示挂号单号并更新余号。
5. 选中有号的排班后，可以在确认挂号区点「新增患者」。保存后系统返回原排班并选中新患者，点「提交挂号」才会扣减号源。
6. 打开导航中的「患者管理」，可以查询、新增或编辑模拟患者。证件号可使用 `DEMO` 加 14 位数字，例如 `DEMO00000000000004`。编辑时留空新证件号可保留原号码。无挂号记录的患者可从编辑页删除。

默认连接 `127.0.0.1:3306` 上的 `hospital_registration` 库。可用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER` 和 `MYSQL_DATABASE` 覆盖默认配置。开发服务器默认只监听本机。

## 第 1 周交接资料

- [数据库字段与模块接口约定](docs/database-fields-and-module-contract.md)
- [挂号流程验证记录](docs/week1-registration-verification.md)
- [挂号流程冒烟测试脚本](scripts/smoke_registration.py)

## 数据库与挂号流程

数据库结构、排班联调及并发演示步骤见 [数据库设计说明书](docs/database-design.md)。

| 表 | 对应实体 | 主要约束 |
| --- | --- | --- |
| `departments` | 科室 | 科室名称唯一 |
| `doctors` | 医生 | 外键关联科室 |
| `schedules` | 排班 | 外键关联医生，每位医生每天一条排班，余号不得小于 0 |
| `patients` | 患者 | 身份证号唯一 |
| `registrations` | 挂号 | 外键关联患者和排班，同一患者对同一排班最多挂号一次 |
| `medical_records` | 病历 | 外键关联挂号，挂号 ID 唯一 |

- [建表脚本](sql/schema.sql)声明主键、外键、唯一约束和索引。[初始化脚本](sql/seed.sql)为项目专用数据库提供全量模拟数据，包括相对导入日期生成的排班，以及一条已完成的挂号和对应病历。重复导入时会保留已有排班的余号。
- 提交挂号时，应用在同一个事务中执行条件更新和挂号插入。更新只匹配日期有效且余号大于 0 的排班，由 InnoDB 串行处理同一排班上的并发写入。插入失败时回滚扣减。
- 演示抢最后一号时，可选择余号为 1 的排班，用两个浏览器会话分别选不同患者并提交。最终只会新增一条挂号记录，余号为 0。

## 科室与医生维护

顶栏的「科室管理」和「医生管理」可以新增、查询、编辑科室和医生。科室名称不能重复，医生必须属于已有科室。已经有排班的医生，包括历史排班，暂不能更换科室，姓名和职称可以修改。不提供删除。规则、交接内容和测试记录见[科室与医生模块说明](docs/department-doctor-module.md)。

演示数据增加了科室「儿科」「皮肤科」，以及没有排班的医生「孟夏」。请不要给孟夏添加排班，否则不能再用她演示换科室。

这组测试使用 `unittest`，数据库由 `MYSQL_TEST_DATABASE` 指定，名称必须以 `_test` 结尾。请与下面 pytest 的 `TEST_MYSQL_DATABASE` 分成两个库：pytest 会清空自己的测试库。

```powershell
$env:MYSQL_TEST_DATABASE = 'hospital_dept_doctor_test'
$env:MYSQL_DATABASE = $env:MYSQL_TEST_DATABASE
.\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
.\.venv\Scripts\python.exe -m unittest tests.test_department_doctor -v
```

应用账号在这个库上需要 `CREATE, REFERENCES, SELECT, INSERT, UPDATE`。没有设置 `MYSQL_TEST_DATABASE` 时整组跳过；设置了但连不上或缺少表时会报错。

## 排班维护

从顶栏进入「排班管理」。可按医生和出诊日期查询排班，包括历史排班。新增时选择医生、出诊日期和初始余号。在列表点「编辑」可修改医生和日期。挂号通过排班编号关联，已有挂号会显示修改后的医生和日期。

在同一编辑页的「调整余号」中填写增减数量。例如输入 `3` 增加三号，输入 `-2` 减少两号。系统在执行更新时按当时的余号计算，并拒绝将余号减到零以下。挂号页仍按当前日期和剩余号源决定是否可预约。

## 病历录入与查询

顶栏的「病历管理」进入病历模块，页面分两部分：

- **待录入病历的挂号**：列出还没有病历的挂号，点「录入病历」进入该挂号单的病历页，填写诊断结果和处方后保存。
- **病历查询**：可按挂号单号精确查询，或按患者姓名做部分匹配。

规则：

- 一条挂号最多一份病历，由 `medical_records.registration_id` 的唯一约束保证；重复录入返回 409，不会覆盖已有病历。
- 保存病历的同一事务中把 `registrations.status` 置为 `completed`，因此"有病历"等同于"已就诊"。
- 诊断结果和处方必填，各最多 2000 字，去掉首尾空白后为空按未填写处理。
- 并发演示：同一张挂号单用两个浏览器窗口同时提交，只有一个成功，另一个提示"已录入过病历"。

字段与接口约定见 [病历模块字段确认与接口设计](docs/medical-record-module-design.md)，用例见 [测试用例清单](docs/test-cases.md)；
测试结果见 [测试报告](docs/test-report.docx)（10 页，含统计与截图）、[自动化执行日志](docs/test-execution-log.md) 和 [缺陷跟踪表](docs/defects.md)；
答辩演示步骤见 [演示脚本](docs/demo-script.md)。

系统设计（分层结构、模块划分、挂号扣号事务、接口清单、部署方式）见 [系统设计说明书](docs/system-design.docx)。

## 自动化测试

答辩前要在新机器上从零复现整套系统，按 [干净环境复现清单](docs/clean-environment-checklist.md) 走一遍（含建库、授权顺序、六个页面自检和常见报错对照）。

测试需要 MySQL，并使用独立的测试库，不会改动演示数据：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

$env:MYSQL_HOST = "127.0.0.1"
$env:MYSQL_PORT = "3306"
$env:MYSQL_USER = "hospital_app"
$env:MYSQL_PASSWORD = "你的密码"
# 可选，默认 hospital_registration_test。不要和 MYSQL_TEST_DATABASE 使用同一个库。
$env:TEST_MYSQL_DATABASE = "hospital_registration_test"

.\.venv\Scripts\python.exe -m pytest -v
```

pytest 会清空 `TEST_MYSQL_DATABASE` 再写入固定数据，因此它必须和科室、医生 unittest 的库分开。测试账号在这个库上需要比应用本身多一条 `DELETE` 权限：

```sql
CREATE DATABASE IF NOT EXISTS hospital_registration_test CHARACTER SET utf8mb4;
GRANT CREATE, REFERENCES, SELECT, INSERT, UPDATE, DELETE ON hospital_registration_test.*
    TO 'hospital_app'@'127.0.0.1';
```

端到端冒烟脚本会通过真实表单走一遍"挂号 → 录入病历 → 重复录入被拒"，需要先启动应用并导入模拟数据：

```powershell
$env:BASE_URL = "http://127.0.0.1:5000"
.\.venv\Scripts\python.exe scripts\smoke_medical_record.py
```
