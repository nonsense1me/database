# 干净环境复现清单

用于答辩前在**另一台机器**（或全新目录、全新数据库）上从零复现整个系统，证明它不是「只在某个人电脑上能跑」。

- 适用范围：Windows 10/11 + PowerShell，macOS/Linux 只需替换虚拟环境路径
- 实测环境：Windows + Python 3.11.9 + MySQL 8.0.46，2026-12-09 按本清单完整跑过一次
- 预计耗时：15–25 分钟（主要是装依赖）

---

## 一、前置条件

| 项 | 要求 | 检查命令 |
|---|---|---|
| Python | 3.10 及以上 | `py --version` |
| MySQL | 8.0.16 及以上，服务已启动 | `mysqladmin -u root -p status` |
| 网络 | 能访问 PyPI（约 30 MB 依赖） | `pip download --no-deps flask -d .` |
| Git | 任意版本 | `git --version` |

> 仓库路径**建议全用英文**。如果路径含中文（例如 `D:\数据库\...`），见第六节第 1 条。

---

## 二、复现步骤

### 1. 取代码

```powershell
git clone https://github.com/nonsense1me/database.git hospital-clean
cd hospital-clean
git checkout zhang        # 或 main，按要验证的分支
git log --oneline -1      # 记下这次验证的提交号，写进验收记录
```

### 2. 建虚拟环境并装依赖

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

`requirements.txt` 只有 Flask 和 mysql-connector-python；`requirements-dev.txt` 额外装 pytest，跑测试才需要。

### 3. 建库与账号（用 root 执行一次）

```sql
CREATE DATABASE IF NOT EXISTS hospital_registration CHARACTER SET utf8mb4;
CREATE USER IF NOT EXISTS 'hospital_app'@'127.0.0.1' IDENTIFIED BY '<自定密码>';
GRANT CREATE, REFERENCES, SELECT, INSERT, UPDATE
    ON hospital_registration.* TO 'hospital_app'@'127.0.0.1';
```

### 4. 建表并导入演示数据

```powershell
$env:MYSQL_HOST = "127.0.0.1"
$env:MYSQL_PORT = "3306"
$env:MYSQL_USER = "hospital_app"
$env:MYSQL_DATABASE = "hospital_registration"
$env:MYSQL_PASSWORD = "<第 3 步设的密码>"
.\.venv\Scripts\python.exe -m flask --app hospital init-db --seed
```

期望输出：`Database tables and demo data are ready.`

### 5. 补 `DELETE` 授权（必须在第 4 步之后）

```sql
GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'127.0.0.1';
GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'localhost';
```

**顺序不能反**：`GRANT ... ON 库.表` 要求表已存在，建表前执行会报
`ERROR 1146 (42S02): Table 'hospital_registration.patients' doesn't exist`。
这也是为什么授权无法和建库合并成一份 SQL 一次跑完。

### 6. 启动

```powershell
.\.venv\Scripts\python.exe -m flask --app hospital run --host 127.0.0.1 --port 5000
```

浏览器打开 <http://127.0.0.1:5000>。

### 7. 六个页面逐个点开

| 路径 | 页面 | 期望 |
|---|---|---|
| `/` | 预约挂号 | 200，下拉框有科室/医生，列表有排班 |
| `/schedules` | 排班管理 | 200，能新增/编辑排班、调整余号 |
| `/departments` | 科室管理 | 200，能新增/编辑科室 |
| `/doctors` | 医生管理 | 200，有排班的医生不能改科室 |
| `/patients` | 患者管理 | 200，能新增/编辑/删除 |
| `/records` | 病历管理 | 200，能按挂号单录入病历 |

### 8. 跑三个冒烟脚本

```powershell
$env:BASE_URL = "http://127.0.0.1:5000"
.\.venv\Scripts\python.exe scripts\smoke_registration.py
.\.venv\Scripts\python.exe scripts\smoke_medical_record.py
.\.venv\Scripts\python.exe scripts\smoke_department_doctor.py
```

三个都应以 `SMOKE TEST PASSED` / `全部通过` 结束。

### 9. 跑自动化测试（需要额外的测试库权限）

测试固定使用独立库 `hospital_registration_test`，不会碰演示库。先授权：

```sql
CREATE DATABASE IF NOT EXISTS hospital_registration_test CHARACTER SET utf8mb4;
GRANT CREATE, DELETE, DROP, ALTER, REFERENCES, SELECT, INSERT, UPDATE
    ON hospital_registration_test.* TO 'hospital_app'@'127.0.0.1';
```

然后：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

---

## 三、本次实测记录（2026-12-09）

在 `D:\...\clean-check\repo` 全新克隆、全新虚拟环境、全新库 `hospital_clean` 上执行：

| 步骤 | 结果 |
|---|---|
| 克隆 + 切分支 | `54b630d feat(排班): 已有挂号的排班同时锁定医生与出诊日期` |
| 建库建账号 | 成功（`GRANT ... patients` 在表不存在时按预期报 1146） |
| `init-db --seed` | `Database tables and demo data are ready.` |
| 建表后补授权 | 成功，无报错 |
| 六个页面 | `/` 200 · `/schedules` 200 · `/departments` 200 · `/doctors` 200 · `/patients` 200 · `/records` 200 |
| `smoke_registration.py` | `SMOKE TEST PASSED`（booking / 重复 409 / 超卖拒绝） |
| `smoke_medical_record.py` | `SMOKE TEST PASSED`（录入 / 重复 409 / 不影响余号） |
| `smoke_department_doctor.py` | `全部通过` |
| 患者删除 | 无挂号患者删除成功；有挂号患者返回 409（受保护） |

> 本次唯一没跑成的是 `pytest`：这台机器上 `pip` 下载依赖时长时间无进展（换清华镜像同样卡在 wheel 下载阶段），因此改用本机已有的 site-packages 完成其余步骤。**换一台能正常下载的机器，第 2 步和第 9 步要各补一次**。

---

## 四、常见报错对照

| 现象 | 原因 | 处理 |
|---|---|---|
| `RuntimeError: Failed raising error.`（连库失败，任何库） | 项目路径含中文，mysql-connector 的 C 扩展加载后无法工作 | 把 `.venv\Lib\site-packages\_mysql_connector.cp311-win_amd64.pyd` 改名为 `.disabled`，驱动会自动回退纯 Python 实现；或把项目放到全英文路径 |
| `ERROR 1142 (42000): DELETE command denied ... 'patients'` | 漏了第 5 步授权 | 补执行 `GRANT DELETE ON hospital_registration.patients ...`（本版本会返回 503 并直接提示这条 SQL） |
| `ERROR 1146 (42S02): Table 'hospital_registration.patients' doesn't exist` | 在第 4 步之前执行了表级 GRANT | 先 `init-db`，再授权 |
| 挂号页显示「没有可预约的排班」 | `seed.sql` 的排班以导入当天为基准生成，放几天就全过期 | 重新执行 `flask --app hospital init-db --seed`，或补一批未来排班 |
| `pip` 长时间无输出、卡在 Downloading | 本机到 PyPI/CDN 的下载被限速或拦截（能打开网页不代表能下包） | 换镜像 `-i https://pypi.tuna.tsinghua.edu.cn/simple`；仍不行就让组员导出 `pip freeze` 的 site-packages 或换网络 |
| `OSError: [WinError 10048] 通常每个套接字地址只允许使用一次` | 端口被上一个实例占用 | 换端口 `--port 5055`，或 `Stop-Process -Id <旧 PID>` |
| 手机打不开、本机却正常 | 服务只监听 `127.0.0.1`；或 Windows 把 Wi-Fi 识别为「公用网络」拦了入站 | 启动加 `--host 0.0.0.0`，并放行 8080/5000 的入站规则 |
| `pytest` 全部 skip，提示无法连接 MySQL | 测试库或授权缺失，见第 9 步 | 建 `hospital_registration_test` 并授予 CREATE/DELETE/DROP/ALTER |

---

## 五、答辩前的三条自检

1. **换机器能跑**：按本清单在一台没装过项目的电脑上走一遍，尤其是第 2、3、5 步。
2. **换库能跑**：用全新的库名（如 `hospital_defense`）跑一次 `init-db --seed`，证明没依赖旧数据。
3. **有号可挂**：演示当天先确认挂号页有未来排班；种子数据过期就补一批。

---

## 六、当前已知缺口

- 退号（取消挂号并归还号源）尚未实现，`registrations.status` 只有 `booked` / `completed`
- 无登录与角色权限，全部页面匿名可访问
- `pytest` 全量回归需在能联网的机器上补跑一次
