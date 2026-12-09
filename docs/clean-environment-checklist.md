# 干净环境复现清单

用于答辩前在另一台机器或全新目录和数据库中复现系统。清单适用于当前四角色版和 Windows PowerShell。首次安装主要耗时在下载依赖。

## 一、前置条件

| 项目 | 检查 |
| --- | --- |
| Python 3.10 及以上 | `py --version` |
| MySQL 8.0.16 及以上且服务已启动 | `mysqladmin -h 127.0.0.1 -P 3306 -u root -p status` |
| Git | `git --version` |
| 依赖下载 | 本机能访问项目使用的 PyPI 源 |

本清单使用本机 MySQL 和模拟数据。初始化脚本会操作指定本机 MySQL 实例上的 `hospital_registration`。已有数据库请先参照 [README 的升级说明](../README.md#本地启动)备份并停止旧应用。

## 二、从零安装

### 1. 取代码和安装依赖

```powershell
git clone https://github.com/nonsense1me/database.git hospital-clean
cd hospital-clean
git switch main
git log -1 --oneline
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

记录 `git log` 输出的提交号。`requirements-dev.txt` 同时安装运行依赖和 pytest。

### 2. 建库、建表、授权并导入模拟数据

```powershell
$env:MYSQL_HOST = '127.0.0.1'
$env:MYSQL_PORT = '3306'
$env:MYSQL_USER = 'hospital_app'
$env:MYSQL_DATABASE = 'hospital_registration'
.\.venv\Scripts\python.exe .vscode/setup_database.py --seed
$env:MYSQL_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'MySQL 应用账号密码' -AsSecureString)).Password
```

初始化脚本会先提示输入 MySQL 的 `root` 密码和 `hospital_app` 密码。成功时显示「数据库和应用账号权限已就绪」。脚本在建表后为 `patients` 授予 `DELETE` 权限，因此无需返回 MySQL 手工补授权。使用 VS Code 也可运行「医院挂号系统：首次初始化数据库」任务。

### 3. 创建职工账号和启动

```powershell
.\.venv\Scripts\python.exe -m flask --app hospital create-account A001 admin admin
.\.venv\Scripts\python.exe -m flask --app hospital create-account A002 registrar registrar
.\.venv\Scripts\python.exe -m flask --app hospital create-account D001 doctor doctor
.\.venv\Scripts\python.exe -m flask --app hospital run --host 127.0.0.1 --port 5000
```

前三条命令分别提示设置系统网页登录密码，`D001` 对应演示医生陈宁。打开 [本地身份选择页](http://127.0.0.1:5000/)，确认首页有四个身份入口。

## 三、按角色验收

切换身份前退出当前账号，也可以使用独立浏览器会话。开始前请确认陈宁的演示排班在挂号页可预约。

| 身份 | 操作与期望 |
| --- | --- |
| 管理员 `admin` | 打开职工、科室、医生和排班管理，确认可新增排班和调整余号。有未退号预约的排班会锁定医生、日期和时段。 |
| 挂号员 `registrar` | 在「患者管理 → 编辑患者 → 开通患者账号」为模拟患者 `测试患者甲` 开通账号并设置密码。为 `测试患者乙` 挂一笔，再从挂号管理退号，确认余号只返还一次。 |
| 患者 | 选择「患者预约挂号」并用刚开通的账号登录。选择陈宁的有号排班提交预约，在「我的挂号」核对挂号单。 |
| 接诊医生 `doctor` | 打开本人待诊列表，为上一笔预约录入模拟诊断和处方，再由患者从「我的挂号」查看已完成病历。 |

## 四、跑冒烟和自动化测试

冒烟脚本会写入演示数据并核对余号，使用专用演示库。在演示库还是新数据时先跑冒烟，避免手工预约占用脚本需要的种子排班。保持 Flask 运行，在另一个 PowerShell 窗口按第二节第 2 步设置 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_DATABASE` 和 `MYSQL_PASSWORD`，再运行下列命令。

```powershell
$env:BASE_URL = 'http://127.0.0.1:5000'
$env:SMOKE_ADMIN_USERNAME = 'admin'
$env:SMOKE_REGISTRAR_USERNAME = 'registrar'
$env:SMOKE_DOCTOR_USERNAME = 'doctor'
$env:SMOKE_ADMIN_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host '管理员网页登录密码' -AsSecureString)).Password
$env:SMOKE_REGISTRAR_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host '挂号员网页登录密码' -AsSecureString)).Password
$env:SMOKE_DOCTOR_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host '医生网页登录密码' -AsSecureString)).Password
.\.venv\Scripts\python.exe scripts\smoke_registration.py
.\.venv\Scripts\python.exe scripts\smoke_medical_record.py
.\.venv\Scripts\python.exe scripts\smoke_department_doctor.py
```

三个脚本最后应输出 `SMOKE TEST PASSED` 或「全部通过」。自动化测试使用两个名称以 `_test` 结尾的独立库。用本机 MySQL 管理账号执行以下命令。

```sql
CREATE DATABASE IF NOT EXISTS hospital_registration_test CHARACTER SET utf8mb4;
CREATE DATABASE IF NOT EXISTS hospital_dept_doctor_test CHARACTER SET utf8mb4;
GRANT CREATE, ALTER, INDEX, REFERENCES, SELECT, INSERT, UPDATE, DELETE
    ON hospital_registration_test.* TO 'hospital_app'@'127.0.0.1';
GRANT CREATE, ALTER, INDEX, REFERENCES, SELECT, INSERT, UPDATE, DELETE
    ON hospital_dept_doctor_test.* TO 'hospital_app'@'127.0.0.1';
```

```powershell
$env:TEST_MYSQL_DATABASE = 'hospital_registration_test'
.\.venv\Scripts\python.exe -m pytest -q
$env:MYSQL_TEST_DATABASE = 'hospital_dept_doctor_test'
$env:MYSQL_DATABASE = $env:MYSQL_TEST_DATABASE
.\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
.\.venv\Scripts\python.exe -m pytest -o 'addopts=' tests/test_department_doctor.py -q
$env:MYSQL_DATABASE = 'hospital_registration'
```

主测试会清理自己的测试库。需要单独复核四角色、患者自助预约和病历访问时，可用 `python -m pytest -q tests/test_identity_entrance.py`。

## 五、常见问题

| 现象 | 处理 |
| --- | --- |
| `ERROR 1142`，删除患者被拒 | 在本机项目库重新运行 `.vscode/setup_database.py`，确认 `hospital_app` 对 `patients` 有 `DELETE` 权限。 |
| `ERROR 1146`，找不到表 | 核对 Flask 连接的库和端口，完成第二节的建表和授权。手工授权时先建表，再授予表级权限。 |
| 登录失败或冒烟报 401 | 确认已创建对应角色账号，`SMOKE_*_PASSWORD` 填的是该角色的网页登录密码。 |
| 网页没有可预约的排班 | 种子排班按导入日期生成。答辩前用专用演示库重新导入模拟数据，或由管理员添加未来排班。 |
| Windows 驱动报 `RuntimeError: Failed raising error.` | 若 Python 或虚拟环境路径含中文，可在英文路径新建虚拟环境并重装依赖后重试。 |
| `pip` 长时间卡在下载 | 换一个可访问 PyPI 的网络后重试。 |
| `OSError: [WinError 10048]` | 端口已占用。启动时换成 `--port 5055`，同时修改浏览器地址和 `BASE_URL`。 |
| pytest 全部跳过或连不上 MySQL | 核对 MySQL 服务、连接参数、独立测试库及其授权。 |

## 六、答辩前自检

1. 在另一台机器或新的虚拟环境里完成初始化，记录 Git 提交号和测试结果。
2. 用患者、挂号员、接诊医生和管理员分别登录，确认预约、退号和病历流程都能走通。
3. 演示当天确认有未来排班，准备专用演示账号和模拟患者。

## 七、当前四角色版复现记录

2026-12-09，在 Windows、Python 3.11.9 和 MySQL 8.0.44 的全新虚拟环境及独立 MySQL 实例中验证 `bb0874e`。初始化、患者表删除授权、三套 HTTP 冒烟和患者账号开通至查看本人病历的流程均通过。主测试通过 99 项，科室与医生测试通过 52 项。

## 附录　小张的旧版实测记录

2026-12-09，小张使用 Windows、Python 3.11.9 和 MySQL 8.0.46，在全新克隆、全新虚拟环境及全新库 `hospital_clean` 上验证了旧版提交 `54b630d`。

| 步骤 | 结果 |
| --- | --- |
| 建库和授权 | 建表前为患者表授权返回 1146，建表后重试通过。 |
| 初始化 | `init-db --seed` 成功创建表并导入演示数据。 |
| 六个页面 | 挂号、排班、科室、医生、患者、病历页面均返回 HTTP 200。 |
| 三个冒烟脚本 | 挂号、病历、科室与医生均通过。 |
| 患者删除 | 无挂号患者删除成功，有挂号患者返回 409。 |
| pytest | 当时依赖下载卡住，未跑全量回归。 |
