"""Provision the local Windows VS Code database and load demo data."""

import os
import subprocess
import sys
from getpass import getpass
from pathlib import Path

import mysql.connector


def main():
    host = "127.0.0.1"
    port = int(os.environ.get("MYSQL_PORT", "3306"))
    print(f"正在配置 MySQL（{host}:{port}）上的 hospital_registration。")
    root_password = getpass("MySQL root 密码: ")
    try:
        with mysql.connector.connect(
            host=host, port=port, user="root", password=root_password,
            autocommit=True, connection_timeout=5,
        ) as admin:
            app_password = getpass("设置 hospital_app 密码（账号已存在时输入原密码）: ")
            if not app_password:
                print("请为 hospital_app 输入非空密码。", file=sys.stderr)
                return 1

            with admin.cursor() as cursor:
                cursor.execute("CREATE DATABASE IF NOT EXISTS hospital_registration CHARACTER SET utf8mb4")
                cursor.execute(
                    "CREATE USER IF NOT EXISTS 'hospital_app'@'127.0.0.1' IDENTIFIED BY %s",
                    (app_password,),
                )
                cursor.execute(
                    "GRANT CREATE, REFERENCES, SELECT, INSERT, UPDATE "
                    "ON hospital_registration.* TO 'hospital_app'@'127.0.0.1'"
                )

            result = subprocess.run(
                [sys.executable, "-m", "flask", "--app", "hospital", "init-db", "--seed"],
                cwd=Path(__file__).resolve().parents[1],
                env={
                    **os.environ,
                    "MYSQL_HOST": host,
                    "MYSQL_PORT": str(port),
                    "MYSQL_DATABASE": "hospital_registration",
                    "MYSQL_USER": "hospital_app",
                    "MYSQL_PASSWORD": app_password,
                },
            )
            if result.returncode != 0:
                return result.returncode

            with admin.cursor() as cursor:
                cursor.execute("GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'127.0.0.1'")
    except mysql.connector.Error as error:
        print(f"初始化失败。MySQL 错误号 {error.errno}，请检查服务、root 密码和账号授权。", file=sys.stderr)
        return 1

    print("数据库已就绪。可以按 F5 启动医院挂号系统。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
