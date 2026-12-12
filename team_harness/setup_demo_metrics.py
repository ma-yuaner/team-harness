"""Write and verify the private configuration for real OTA daily report previews."""

import argparse
from contextlib import closing
import getpass
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from .report_delivery import COLUMNS


def collect():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("请直接在终端运行，密码输入不会显示。")
    host = input("demo_metrics MySQL 主机：").strip()
    port = input("端口 [3306]：").strip() or "3306"
    user = input("只读账号：").strip()
    if not host or not user or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("请填写主机、有效端口和只读账号。")
    config = {"host": host, "port": int(port), "user": user,
              "password": getpass.getpass("密码："), "database": "demo_metrics"}
    ca = input("公司 MySQL CA 路径（如已提供）：").strip()
    if ca:
        cert = Path(ca).expanduser().resolve()
        if not cert.is_file():
            raise ValueError("找不到指定的 CA 证书。")
        config["ssl_ca"] = str(cert)
    return config


def main():
    import pymysql

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/v3-live/demo_metrics.connection.json"))
    parser.add_argument("--from-existing-env", action="store_true",
                        help="reuse the existing HARNESS_FLIGHTS_DB variable when available")
    args = parser.parse_args()
    if args.output.exists():
        parser.exit(1, "已有连接配置，已保留。\n")
    try:
        config = json.loads(os.environ["HARNESS_FLIGHTS_DB"]) if args.from_existing_env else collect()
        if not isinstance(config, dict) or set(config) - {
            "host", "port", "user", "password", "database", "ssl_ca"
        } or config.get("database") != "demo_metrics":
            raise ValueError("连接参数须对应已获准的 demo_metrics 只读账号。")
        tls = {"ssl_verify_cert": True, "ssl_verify_identity": True} if config.get("ssl_ca") else {}
        with closing(pymysql.connect(**config, **tls, connect_timeout=5,
                                    read_timeout=8, write_timeout=5)) as connection:
            with connection.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                columns = ", ".join(COLUMNS)
                cursor.execute(f"SELECT operator_date, ota_code, data_source, {columns} "
                               "FROM daily_platform_metrics LIMIT 0")
    except pymysql.MySQLError as error:
        code = error.args[0] if error.args and isinstance(error.args[0], int) else "无"
        parser.exit(1, f"连接或字段读取校验失败（错误码 {code}），配置未保存。\n")
    except (ValueError, KeyError, OSError, TypeError):
        parser.exit(1, "无法使用该连接信息。请核对主机、只读账号、数据库和 CA 证书。\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent) as temporary:
            json.dump(config, temporary, ensure_ascii=False)
            temporary.write("\n")
            temporary.flush()
            os.link(temporary.name, args.output)
    except FileExistsError:
        parser.exit(1, "已有连接配置，已保留。\n")
    print("demo_metrics.daily_platform_metrics 只读字段校验通过。")
    print(f"连接配置已保存：{args.output.resolve()}")


if __name__ == "__main__":
    main()
