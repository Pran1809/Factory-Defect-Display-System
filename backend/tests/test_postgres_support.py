"""PostgreSQL support that can be checked without a PostgreSQL server: connection handling, case-insensitive login,
test-database safety guards, the schema compiling for PostgreSQL, and the MySQL -> PostgreSQL copy tool's checks
(its dry run reads the MySQL test database for real)."""
import datetime as dt

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from sqlalchemy.engine import make_url

from .conftest import H, TEST_DB, check_test_database


# ---------------------------------------------------------------- connection strings and SSL

def test_urls_pick_the_bundled_drivers():
    from app.db import is_postgres, normalize_url
    assert normalize_url("postgresql://u:p@h:5432/postgres").drivername == "postgresql+pg8000"
    assert normalize_url("postgres://u:p@h:5432/postgres").drivername == "postgresql+pg8000"
    assert normalize_url("mysql://u:p@h/db").drivername == "mysql+pymysql"
    assert normalize_url("mysql+pymysql://u:p@h/db").drivername == "mysql+pymysql"
    assert is_postgres("postgresql://u:p@h/db") and not is_postgres("mysql+pymysql://u:p@h/db")


def test_postgres_ssl_modes(monkeypatch, tmp_path):
    import ssl
    from app.config import get_settings
    from app.db import DatabaseSSLError, _pg_ssl, make_engine, normalize_url
    supa = normalize_url("postgresql://u:p@aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require")
    other = normalize_url("postgresql://u:p@db.example.net:5432/app")
    local = normalize_url("postgresql://u:p@localhost:5432/x")

    # Supabase never silently falls back to an unchecked connection
    with pytest.raises(DatabaseSSLError, match="DATABASE_SSL_ROOT_CERT"):
        _pg_ssl(supa, "auto", None)
    with pytest.raises(DatabaseSSLError, match="DATABASE_SSL_ROOT_CERT"):
        _pg_ssl(supa, "verify", None)
    for weak in ("disable", "allow", "prefer"):  # a pasted address cannot quietly turn encryption off for Supabase
        with pytest.raises(DatabaseSSLError, match="unencrypted"):
            _pg_ssl(normalize_url(f"postgresql://u:p@db.abc.supabase.co:5432/postgres?sslmode={weak}"), "auto", None)
    assert _pg_ssl(normalize_url("postgresql://u:p@localhost/x?sslmode=disable"), "auto", None)[1] is None
    # local development keeps working without SSL
    u, ctx = _pg_ssl(local, "auto", None)
    assert ctx is None
    # other remote hosts: encrypted (require) unless verification is asked for
    u, ctx = _pg_ssl(other, "auto", None)
    assert ctx.verify_mode == ssl.CERT_NONE and not ctx.check_hostname
    _, ctx = _pg_ssl(other, "verify", None)  # public CAs of this computer
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    # explicit choices
    u, ctx = _pg_ssl(supa, "require", None)
    assert "sslmode" not in u.query and ctx.verify_mode == ssl.CERT_NONE
    assert _pg_ssl(supa, "disable", None)[1] is None
    with pytest.raises(DatabaseSSLError):
        _pg_ssl(supa, "sometimes", None)
    # a CA file that does not exist or is not a certificate is a clear error, never a silent downgrade
    with pytest.raises(DatabaseSSLError, match="not found"):
        _pg_ssl(supa, "verify", str(tmp_path / "missing.crt"))
    with pytest.raises(DatabaseSSLError, match="backend"):  # relative: read from the backend folder
        _pg_ssl(supa, "verify", "certs/does-not-exist.crt")
    junk = tmp_path / "junk.crt"
    junk.write_text("not a certificate")
    with pytest.raises(DatabaseSSLError, match="not a valid CA"):
        _pg_ssl(supa, "verify", str(junk))
    # the engine is built without connecting, and its address never shows the password
    monkeypatch.setattr(get_settings(), "database_ssl", "disable")
    eng = make_engine("postgresql://u:p@db.example.supabase.co:5432/postgres", serverless=True)
    assert eng.dialect.name == "postgresql" and eng.dialect.driver == "pg8000"
    assert ":p@" not in eng.url.render_as_string(hide_password=True)


# ---------------------------------------------------------------- login ignores capitalisation

def test_login_username_is_case_insensitive(app_client, admin):
    from fastapi.testclient import TestClient
    from app.main import app
    for name in ("ADMIN", " Admin ", "aDmIn"):
        c = TestClient(app)
        r = c.post("/api/auth/login", json={"username": name, "password": "Plant#Quality26"}, headers=H)
        assert r.status_code == 200, (name, r.text)
        assert c.get("/api/auth/me", headers=H).json()["username"] == "admin"
    r = TestClient(app).post("/api/auth/login", json={"username": "ADMIN", "password": "wrong"}, headers=H)
    assert r.status_code == 401


def test_exact_spelling_wins_when_two_accounts_differ_only_in_case(app_client):
    """Only possible on PostgreSQL (MySQL's unique index already ignores case, checked below)."""
    from types import SimpleNamespace as A
    from sqlalchemy.exc import IntegrityError
    from app.db import SessionLocal
    from app.models import Administrator
    from app.security import find_admin, pick_admin
    oldest, twin = A(id=1, username="admin"), A(id=2, username="Admin")
    assert pick_admin([oldest, twin], "Admin") is twin
    assert pick_admin([oldest, twin], "admin") is oldest
    assert pick_admin([oldest, twin], "ADMIN") is oldest  # no exact match: the oldest account
    assert pick_admin([], "admin") is None
    with SessionLocal() as db:
        assert find_admin(db, "   ") is None
        if db.get_bind().dialect.name == "mysql":
            db.add(Administrator(username="ADMIN", password_hash="x", must_change_password=True))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()


# ---------------------------------------------------------------- tests never touch a real database

@pytest.mark.parametrize("url", [
    "postgresql://postgres:x@db.abcdefghijkl.supabase.co:5432/postgres_test",
    "postgresql://postgres.abc:x@aws-0-ap-south-1.pooler.supabase.com:6543/test",
    "mysql+pymysql://u:p@localhost:3306/defect_display",
])
def test_test_database_guard(url):
    with pytest.raises(pytest.UsageError):
        check_test_database(make_url(url))


def test_current_test_database_passes_the_guard():
    check_test_database(make_url(TEST_DB))


# ---------------------------------------------------------------- schema on PostgreSQL

def test_every_table_compiles_for_postgresql():
    from app.db import Base
    d = postgresql.dialect()
    for t in Base.metadata.sorted_tables:
        ddl = str(CreateTable(t).compile(dialect=d))
        assert "MEDIUMTEXT" not in ddl and "ENGINE" not in ddl and "utf8mb4" not in ddl
        for ix in t.indexes:
            str(CreateIndex(ix).compile(dialect=d))
    ddl = str(CreateTable(Base.metadata.tables["administrators"]).compile(dialect=d))
    assert "BOOLEAN" in ddl and "SERIAL" in ddl


def test_migration_0006_has_a_postgresql_branch():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "migrations" / "versions" / "0006_parts_media_plant.py").read_text()
    assert "dialect.name == 'postgresql'" in src and "SET part_id = p.id" in src and "FROM defective_parts p" in src
    assert "JOIN defective_parts p ON p.complaint_id = t.complaint_id AND p.sort_order = 0" in src  # MySQL kept


# ---------------------------------------------------------------- MySQL -> PostgreSQL copy tool

def test_digest_treats_mysql_and_postgres_values_alike():
    from app.db import Base
    from app.services.db_copy import digest_rows
    t = Base.metadata.tables["administrators"]
    base = {"id": 1, "username": "admin", "password_hash": "$2b$12$abc", "must_change_password": False,
            "token_version": 3, "is_active": True, "last_login_at": dt.datetime(2026, 12, 11, 9, 1, 2),
            "created_at": dt.datetime(2026, 12, 10, 8, 0, 0), "updated_at": dt.datetime(2026, 12, 10, 8, 0, 0)}
    mysql_row = {**base, "must_change_password": 0, "is_active": 1}  # how MySQL may hand back yes/no columns
    assert digest_rows(t, [mysql_row]) == digest_rows(t, [base])
    assert digest_rows(t, [{**base, "password_hash": "$2b$12$abd"}]) != digest_rows(t, [base])
    assert digest_rows(t, [{**base, "is_active": False}]) != digest_rows(t, [base])


def test_copy_refuses_wrong_engines():
    from app.services.db_copy import CopyError, run
    my = create_engine("mysql+pymysql://u:p@localhost:3306/a")
    pg = create_engine("postgresql+pg8000://u:p@localhost:5432/a")
    with pytest.raises(CopyError, match="source must be MySQL"):
        run(pg, None)
    with pytest.raises(CopyError, match="target must be PostgreSQL"):
        run(my, create_engine("mysql+pymysql://u:p@localhost:3306/b"))
    with pytest.raises(CopyError, match="needs a target"):
        run(my, None, apply=True)


@pytest.mark.skipif(make_url(TEST_DB).get_backend_name() != "mysql",
                    reason="the copy reads from MySQL; this suite run uses a PostgreSQL test database")
def test_copy_dry_run_reads_mysql_consistently_and_writes_nothing(app_client, admin):
    from sqlalchemy import func, select
    from app.db import Base, SessionLocal, make_engine
    from app.services.db_copy import run, tables
    r = admin.post("/api/admin/complaints", headers=H, json={})
    with SessionLocal() as db:
        before = {t.name: db.execute(select(func.count()).select_from(t)).scalar() for t in tables()}
    lines = []
    eng = make_engine(TEST_DB, serverless=True)
    try:
        rep = run(eng, None, progress=lines.append)
    finally:
        eng.dispose()
    assert rep.ok and not rep.committed and rep.source_version
    assert {k: v["source_rows"] for k, v in rep.tables.items()} == before
    assert set(rep.tables) == {t.name for t in Base.metadata.sorted_tables}
    assert all(len(v["source_sha256"]) == 64 for v in rep.tables.values())
    with SessionLocal() as db:
        assert {t.name: db.execute(select(func.count()).select_from(t)).scalar() for t in tables()} == before
    assert any("read-only" in x for x in lines)
    assert "Plant#Quality26" not in rep.to_json() and "defectpass" not in rep.to_json()


def test_media_rows_keep_their_storage_references():
    """The copy moves rows as they are: stored_filename + storage_backend are what the app uses to reach the
    bucket, so photos already in Supabase need no re-upload."""
    from app.db import Base
    from app.services.db_copy import digest_rows
    t = Base.metadata.tables["media_attachments"]
    assert {"stored_filename", "storage_backend"} <= {c.name for c in t.columns}
    row = {c.name: None for c in t.columns} | {"id": 12, "stored_filename": "complaint_9/a.jpg", "storage_backend": "supabase"}
    assert digest_rows(t, [row]) != digest_rows(t, [row | {"storage_backend": "local"}])
