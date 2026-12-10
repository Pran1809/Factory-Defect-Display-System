"""Database helper used by RUN-APPLICATION.ps1. Never prints passwords.

Commands:
  check                  Test DATABASE_URL from backend/.env. Exit 0 = OK.
  create HOST PORT USER  Create databases + app user with the MySQL admin password taken from the
                         DD_MYSQL_ROOT_PASSWORD environment variable, then write backend/.env.
                         Existing databases and tables are never dropped.
  set-anthropic-key      Store the key from DD_ANTHROPIC_KEY in backend/.env (other lines kept).
  info                   Print table names and row counts of the app database.

Exit codes: 0 ok, 2 cannot connect, 3 access denied (wrong password), 4 other error.
"""
import json
import os
import secrets
import shutil
import string
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlparse

import pymysql

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
ENV = BACKEND / ".env"
EXAMPLE = BACKEND / ".env.example"
APP_DB, TEST_DB, APP_USER = "defect_display", "defect_display_test", "defect_display_app"


def out(**data):
    print(json.dumps(data))


def read_env() -> dict:
    values = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip()
    return values


def write_env(updates: dict) -> None:
    """Update keys in backend/.env, keeping every other line. Backs up an existing file first."""
    if ENV.exists():
        backup = BACKEND / f".env.backup-{datetime.now():%Y%m%d-%H%M%S}"
        shutil.copy2(ENV, backup)
        lines = ENV.read_text(encoding="utf-8").splitlines()
    else:
        lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    done = set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in updates:
            lines[i] = f"{key}={updates[key]}"
            done.add(key)
    for k, v in updates.items():
        if k not in done:
            lines.append(f"{k}={v}")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_url(url: str) -> dict:
    u = urlparse(url.replace("mysql+pymysql://", "mysql://", 1))
    return {"host": u.hostname or "localhost", "port": u.port or 3306, "user": unquote(u.username or ""),
            "password": unquote(u.password or ""), "database": (u.path or "/").lstrip("/")}


def classify(e: Exception) -> int:
    code = e.args[0] if getattr(e, "args", None) else 0
    if code in (1045, 1698):
        return 3
    if code in (2003, 2005, 2006, 2013):
        return 2
    return 4


def cmd_check() -> int:
    url = read_env().get("DATABASE_URL", "")
    if not url or "CHANGE_ME" in url:
        out(ok=False, reason="DATABASE_URL not configured")
        return 2
    p = parse_url(url)
    try:
        conn = pymysql.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                               database=p["database"], connect_timeout=8, charset="utf8mb4")
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()[0]
            cur.execute("SHOW TABLES")
            tables = [r[0] for r in cur.fetchall()]
        conn.close()
        out(ok=True, mysql_version=version, database=p["database"], tables=len(tables))
        return 0
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=f"{type(e).__name__}: {e.args[1] if len(getattr(e, 'args', ())) > 1 else e}")
        return classify(e)


def cmd_create(host: str, port: int, admin_user: str) -> int:
    admin_password = os.environ.get("DD_MYSQL_ROOT_PASSWORD", "")
    try:
        conn = pymysql.connect(host=host, port=port, user=admin_user, password=admin_password,
                               connect_timeout=8, charset="utf8mb4", autocommit=True)
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=f"{type(e).__name__}: {e.args[1] if len(getattr(e, 'args', ())) > 1 else e}")
        return classify(e)

    app_password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(28))
    notes = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()[0]
            for db in (APP_DB, TEST_DB):
                cur.execute("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s", (db,))
                exists = cur.fetchone()[0] == 1
                if exists:
                    cur.execute("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (db,))
                    notes.append(f"database {db} already exists with {cur.fetchone()[0]} tables - kept as is")
                else:
                    cur.execute(f"CREATE DATABASE `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
                    notes.append(f"database {db} created")
            for h in ("localhost", "127.0.0.1"):
                cur.execute("SELECT COUNT(*) FROM mysql.user WHERE user=%s AND host=%s", (APP_USER, h))
                if cur.fetchone()[0]:
                    cur.execute("ALTER USER %s@%s IDENTIFIED BY %s", (APP_USER, h, app_password))
                    notes.append(f"user {APP_USER}@{h} existed - password reset for this app")
                else:
                    cur.execute("CREATE USER %s@%s IDENTIFIED BY %s", (APP_USER, h, app_password))
                    notes.append(f"user {APP_USER}@{h} created")
                for db in (APP_DB, TEST_DB):
                    cur.execute(f"GRANT ALL PRIVILEGES ON `{db}`.* TO %s@%s", (APP_USER, h))
            cur.execute("FLUSH PRIVILEGES")
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=f"{type(e).__name__}: {e.args[1] if len(getattr(e, 'args', ())) > 1 else e}", notes=notes)
        return classify(e)
    finally:
        conn.close()

    pw = quote_plus(app_password)
    write_env({
        "DATABASE_URL": f"mysql+pymysql://{APP_USER}:{pw}@127.0.0.1:{port}/{APP_DB}?charset=utf8mb4",
        "TEST_DATABASE_URL": f"mysql+pymysql://{APP_USER}:{pw}@127.0.0.1:{port}/{TEST_DB}?charset=utf8mb4",
    })
    out(ok=True, mysql_version=version, notes=notes, env_written=str(ENV))
    return 0


def cmd_set_anthropic_key() -> int:
    key = os.environ.get("DD_ANTHROPIC_KEY", "").strip()
    if not key:
        out(ok=False, reason="no key given")
        return 4
    write_env({"ANTHROPIC_API_KEY": key})
    out(ok=True)
    return 0


def cmd_info() -> int:
    p = parse_url(read_env().get("DATABASE_URL", ""))
    try:
        conn = pymysql.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                               database=p["database"], connect_timeout=8)
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES")
            tables = {}
            for (t,) in cur.fetchall():
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                tables[t] = cur.fetchone()[0]
        conn.close()
        out(ok=True, tables=tables)
        return 0
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=str(e))
        return classify(e)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "check":
            sys.exit(cmd_check())
        if cmd == "create":
            sys.exit(cmd_create(sys.argv[2], int(sys.argv[3]), sys.argv[4]))
        if cmd == "set-anthropic-key":
            sys.exit(cmd_set_anthropic_key())
        if cmd == "info":
            sys.exit(cmd_info())
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=f"{type(e).__name__}: {e}")
        sys.exit(4)
    print(__doc__)
    sys.exit(4)
