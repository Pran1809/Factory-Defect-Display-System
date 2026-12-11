"""Database helper used by RUN-APPLICATION.ps1. Never prints passwords or connection strings.

Works with MySQL (local) and PostgreSQL (for example Supabase). DATABASE_URL is read from the environment if set,
otherwise from backend/.env - the same rule the application uses.

Commands:
  engine                 Print which database DATABASE_URL uses ("mysql" or "postgresql"). Does not connect.
  check                  Test DATABASE_URL READ-ONLY and report the schema version. Exit 0 = connection OK.
                         PostgreSQL uses the application's own connection code (SSL certificate verification).
  create HOST PORT USER  MySQL only: create databases + app user with the MySQL admin password taken from the
                         DD_MYSQL_ROOT_PASSWORD environment variable, then write backend/.env.
                         Existing databases and tables are never dropped. REFUSED when DATABASE_URL is PostgreSQL,
                         so a PostgreSQL DATABASE_URL is never rewritten.
  set-anthropic-key      Store the key from DD_ANTHROPIC_KEY in backend/.env (other lines kept).
  info                   Print table names and row counts of the app database (read-only).

Exit codes: 0 ok, 2 cannot connect, 3 access denied (wrong password), 4 other error, 5 SSL / certificate problem.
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
        for line in ENV.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip()
    return values


def database_url() -> str:
    """DATABASE_URL as the application sees it: an environment variable wins over backend/.env."""
    return (os.environ.get("DATABASE_URL") or read_env().get("DATABASE_URL", "")).strip().strip('"').strip("'")


def engine_of(url: str) -> str:
    scheme = url.split("://", 1)[0].split("+", 1)[0].lower() if "://" in url else ""
    return {"postgres": "postgresql", "postgresql": "postgresql", "mysql": "mysql"}.get(scheme, "unknown")


def _app():
    """The application's own database code (same driver, SSL verification and safe error messages)."""
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from app.db import make_engine
    from app.services import db_copy
    return make_engine, db_copy


def code_head() -> str | None:
    try:
        _, db_copy = _app()
        return db_copy.code_head()
    except Exception:  # noqa: BLE001
        return None


def cmd_engine() -> int:
    url = database_url()
    eng = engine_of(url)
    out(ok=eng != "unknown", engine=eng, configured=bool(url) and "CHANGE_ME" not in url)
    return 0 if eng != "unknown" else 4


def _pg_check(url: str, with_counts: bool = False) -> int:
    """PostgreSQL: connect with the app's settings in a READ ONLY transaction. Never writes."""
    from sqlalchemy import text
    make_engine, db_copy = _app()
    from app.db import DatabaseSSLError
    from app.config import get_settings
    s = get_settings()
    try:
        eng = make_engine(url, serverless=True, hide_parameters=True)
    except DatabaseSSLError as e:
        out(ok=False, engine="postgresql", reason=str(e))
        return 5
    except Exception as e:  # noqa: BLE001
        out(ok=False, engine="postgresql", reason=db_copy.safe_error(e))
        return 4
    try:
        with eng.connect() as c:
            c.exec_driver_sql("START TRANSACTION READ ONLY")
            version = c.execute(text("SHOW server_version")).scalar()
            tables = [r[0] for r in c.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() ORDER BY 1"))]
            schema = c.execute(text("SELECT version_num FROM alembic_version")).scalar() if "alembic_version" in tables else None
            counts = {t: c.execute(text(f'SELECT count(*) FROM "{t}"')).scalar() for t in tables} if with_counts else None
            c.exec_driver_sql("ROLLBACK")
    except Exception as e:  # noqa: BLE001
        msg = db_copy.safe_error(e)
        code = 3 if "28P01" in msg or "28000" in msg else 5 if "certificate" in msg or "encrypted connection" in msg \
            else 2 if "connect" in msg.lower() or "reached" in msg else 4
        out(ok=False, engine="postgresql", reason=msg)
        return code
    finally:
        eng.dispose()
    if with_counts:
        out(ok=True, engine="postgresql", tables=counts)
    else:
        head = code_head()
        out(ok=True, engine="postgresql", server_version=version, tables=len(tables), schema_version=schema,
            code_version=head, schema_current=schema is not None and schema == head,
            ssl=s.database_ssl, certificate_verified=s.database_ssl == "verify" or bool(s.database_ssl_root_cert))
    return 0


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
    url = database_url()
    if not url or "CHANGE_ME" in url:
        out(ok=False, reason="DATABASE_URL not configured")
        return 2
    if engine_of(url) == "postgresql":
        return _pg_check(url)
    p = parse_url(url)
    try:
        conn = pymysql.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                               database=p["database"], connect_timeout=8, charset="utf8mb4")
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()[0]
            cur.execute("SHOW TABLES")
            tables = [r[0] for r in cur.fetchall()]
            schema = None
            if "alembic_version" in tables:
                cur.execute("SELECT version_num FROM alembic_version")
                row = cur.fetchone()
                schema = row[0] if row else None
        conn.close()
        head = code_head()
        out(ok=True, engine="mysql", mysql_version=version, database=p["database"], tables=len(tables),
            schema_version=schema, code_version=head, schema_current=schema is not None and schema == head)
        return 0
    except Exception as e:  # noqa: BLE001
        out(ok=False, reason=f"{type(e).__name__}: {e.args[1] if len(getattr(e, 'args', ())) > 1 else e}")
        return classify(e)


def cmd_create(host: str, port: int, admin_user: str) -> int:
    if engine_of(database_url()) == "postgresql":
        out(ok=False, reason="DATABASE_URL uses PostgreSQL. 'create' only sets up a local MySQL database and would "
                             "replace DATABASE_URL, so it was refused. Nothing was changed.")
        return 4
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
    url = database_url()
    if engine_of(url) == "postgresql":
        return _pg_check(url, with_counts=True)
    p = parse_url(url)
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
        if cmd == "engine":
            sys.exit(cmd_engine())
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
