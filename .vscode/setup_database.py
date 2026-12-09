"""Provision or migrate the local database, then grant application permissions."""

import os
import sys
from getpass import getpass
from pathlib import Path

import mysql.connector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hospital.migration import SQL_DIRECTORY, prepare_database


def main():
    host = "127.0.0.1"
    port = int(os.environ.get("MYSQL_PORT", "3306"))
    root_password = getpass("MySQL root 密码: ")
    app_password = getpass("设置 hospital_app 密码（账号已存在时输入原密码）: ")
    if not app_password:
        print("请为 hospital_app 输入非空密码。", file=sys.stderr)
        return 1

    try:
        with mysql.connector.connect(
            host=host, port=port, user="root", password=root_password,
            autocommit=True, charset="utf8mb4", connection_timeout=5,
        ) as admin:
            sql = (SQL_DIRECTORY / "init_privileges.sql").read_text(encoding="utf-8")
            provision, grant_delete = sql.split("-- After schema setup")
            with admin.cursor() as cursor:
                cursor.execute(provision, (app_password,))
                while cursor.nextset():
                    pass
            admin.database = "hospital_registration"
            prepare_database(admin, seed="--seed" in sys.argv)
            with admin.cursor() as cursor:
                cursor.execute(grant_delete)
    except (mysql.connector.Error, RuntimeError) as error:
        print(f"初始化失败。{error}", file=sys.stderr)
        return 1

    print("数据库和应用账号权限已就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
