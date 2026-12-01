# 医院挂号系统

数据库课程项目，使用 Flask、MySQL 和 InnoDB。当前版本可按科室和医生筛选排班、选择已有的模拟患者、提交挂号并查看挂号单号和更新后的余号。患者资料维护、手工排班和病历录入界面属于后续模块。

## 本地启动

需要 Python 3.10+ 和 MySQL 8.0.16+。以下命令在仓库根目录运行。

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
   .\.venv\Scripts\python.exe -m flask --app hospital run
   ```

   macOS/Linux 可使用 `python3 -m venv .venv` 和 `.venv/bin/python`，在 Bash 中通过 `read -rsp 'MySQL password: ' MYSQL_PASSWORD` 和 `export MYSQL_PASSWORD` 设置密码。

3. 打开 [本地挂号页](http://127.0.0.1:5000)。任选一个有号的排班和一个模拟患者，提交后页面会显示挂号单号，余号减 1。

默认连接 `127.0.0.1:3306` 上的 `hospital_registration` 库。可用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER` 和 `MYSQL_DATABASE` 覆盖默认配置。开发服务器默认只监听本机。

## 第 1 周交接资料

- [数据库字段与模块接口约定](docs/database-fields-and-module-contract.md)
- [挂号流程验证记录](docs/week1-registration-verification.md)
- [挂号流程冒烟测试脚本](scripts/smoke_registration.py)

## 数据库与挂号流程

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
- 演示最后一个号时，可选择次日陈宁的排班。若还剩 1 号，可用两个浏览器窗口分别选不同患者并提交，最终只会新增一条挂号记录，余号为 0。
