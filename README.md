# 医院挂号系统

数据库课程项目，使用 Flask、MySQL 8 和 InnoDB。首页按患者、挂号员、接诊医生和管理员提供独立入口，覆盖患者自助预约、患者建档、退号、病历查询和运营管理。

## 本地启动

需要 Python 3.10+ 和 MySQL 8.0.16+。启动 MySQL 后，在仓库根目录运行以下 PowerShell 命令。

```powershell
py -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
./.venv/Scripts/python.exe .vscode/setup_database.py --seed
```

按提示输入本机 MySQL root 密码和应用账号密码。命令使用 [初始化授权脚本](sql/init_privileges.sql) 创建项目库和账号、部署数据库结构，并授予应用账号业务读写权限和患者表删除权限。VS Code 中也可以运行「医院挂号系统：首次初始化数据库」任务。

已有六表数据库先备份并停止旧版应用，再运行同一命令进行原地迁移。迁移保留旧主键、挂号、病历和余号，原排班统一迁为全天。请在「职工管理」补齐旧医生的档案和挂号费。旧挂号实收费用及旧病历实际接诊人显示为未知。仅部署结构时省略 `--seed`，并先在职工表录入首个管理账号关联的职工档案。

已有职工登录账号的版本也需要重新运行初始化命令一次，为账号表增加患者绑定字段。随后重启 Flask，保留已有账号及密码。

首次部署时，设置数据库连接，按提示创建三个职工账号并设置密码。模拟数据中 A001 是管理员，A002 是挂号员，D001 是陈宁。若从旧库迁入陈宁，请在 `staff` 中查找他的实际工号。

```powershell
$env:MYSQL_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'MySQL 应用账号密码' -AsSecureString)).Password
./.venv/Scripts/python.exe -m flask --app hospital create-account A001 admin admin
./.venv/Scripts/python.exe -m flask --app hospital create-account A002 registrar registrar
./.venv/Scripts/python.exe -m flask --app hospital create-account D001 doctor doctor
./.venv/Scripts/python.exe -m flask --app hospital run
```

打开 [本地身份选择页](http://127.0.0.1:5000/)。新患者可选「首次开户」。已有档案的患者由挂号员在「患者管理 → 编辑患者」核验后签发激活码，患者凭患者编号和激活码自行设置用户名和密码。忘记密码的患者在窗口核验后领取重置码，再从首页选「找回密码」。演示步骤见 [患者账号交接与验收](docs/patient-account-handoff.md)。

应用默认连接 `127.0.0.1:3306` 上的 `hospital_registration` 库。可用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_DATABASE` 配置连接。可设置 `FLASK_SECRET_KEY` 使服务重启后会话保持有效。

## 业务入口

- **患者**按科室和医生选择排班，只能为本人预约，能查看自己的挂号与已完成病历。退号由挂号窗口办理。
- **管理员**维护科室和职工档案，按岗位、科室、在职状态筛选，支持调科和停用。医生扩展资料包含执业证号、挂号费和独立排班资格。排班支持上午、下午和全天。有效挂号会锁定排班的医生、日期和时段。
- **挂号员**建档并预约，挂号单保存实收费用快照。「挂号管理」可取消尚未接诊且无病历的挂号，成功时返还一个号源。退号记录保留，同一个患者可重新预约。
- **接诊医生**查看本人排班下的待诊患者及病历。保存时记录当前登录医生并完成挂号。每张挂号单最多一份病历。

## 验证

答辩前要在新机器上从零复现整套系统，按 [干净环境复现清单](docs/clean-environment-checklist.md) 走一遍（建库、授权顺序、六个页面自检和常见报错对照）。

自动化测试会重置 `TEST_MYSQL_DATABASE` 对应的数据库，默认 `hospital_registration_test`，自定义库名也须以 `_test` 结尾。先用 MySQL 管理员建独立测试库，测试账号需要在测试库有 `CREATE, REFERENCES, SELECT, INSERT, UPDATE, DELETE` 权限。复用旧结构测试库升级时还需要 `ALTER` 权限。

```powershell
./.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
./.venv/Scripts/python.exe -m pytest -v
```

科室和医生模块另用 `MYSQL_TEST_DATABASE` 指定专门的 `_test` 库。先以该库运行 `flask --app hospital init-db` 建表，再运行 `python -m pytest -o "addopts=" tests/test_department_doctor.py`。两组测试使用不同数据库。

冒烟脚本需要运行中的应用、隔离演示库和相应账号。配置 `SMOKE_REGISTRAR_USERNAME`、`SMOKE_REGISTRAR_PASSWORD`。病历脚本额外使用 `SMOKE_DOCTOR_USERNAME`、`SMOKE_DOCTOR_PASSWORD`，科室与医生脚本额外使用 `SMOKE_ADMIN_USERNAME`、`SMOKE_ADMIN_PASSWORD`。可用 `BASE_URL` 指定应用地址，默认 `http://127.0.0.1:5000`。

```powershell
./.venv/Scripts/python.exe scripts/smoke_registration.py
./.venv/Scripts/python.exe scripts/smoke_medical_record.py
./.venv/Scripts/python.exe scripts/smoke_department_doctor.py
```

## 课程文档

- [数据库设计说明书](docs/database-design.md)
- [数据库字段与模块接口约定](docs/database-fields-and-module-contract.md)
- [测试用例清单](docs/test-cases.md)
- [答辩演示脚本](docs/demo-script.md)
