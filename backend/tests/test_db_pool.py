"""Vercel connection reuse: a small pool that survives frozen instances, dead connections and a busy or missing
database. Runs against the local test database (PostgreSQL or MySQL); nothing hosted is contacted."""
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout
from sqlalchemy.pool import NullPool, QueuePool

from .conftest import TEST_DB

POSTGRES = TEST_DB.startswith("postgres")


@pytest.fixture
def settings(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    for k, v in {"db_reuse_connections": True, "db_pool_size": 1, "db_max_overflow": 2,
                 "db_pool_timeout_seconds": 10, "db_pool_recycle_seconds": 240, "db_ping_after_seconds": 30}.items():
        monkeypatch.setattr(s, k, v)
    return s


def _pid(conn):
    return conn.execute(text("SELECT pg_backend_pid()" if POSTGRES else "SELECT CONNECTION_ID()")).scalar()


def _kill(pid):
    from app.db import make_engine
    other = make_engine(TEST_DB, serverless=True)
    with other.connect() as c:
        c.execute(text(f"SELECT pg_terminate_backend({int(pid)})" if POSTGRES else f"KILL {int(pid)}"))
        c.commit()
    other.dispose()
    time.sleep(0.3)


def test_app_engine_on_vercel_keeps_a_small_pool(settings):
    from app.db import make_engine
    eng = make_engine(TEST_DB, serverless=True, reuse=True)
    try:
        assert isinstance(eng.pool, QueuePool)
        assert eng.pool.size() == 1 and eng.pool._max_overflow == 2 and eng.pool._timeout == 10
        assert eng.pool._recycle == 240
        with eng.connect() as c:
            first = _pid(c)
        with eng.connect() as c:          # the next request uses the SAME connection: no new handshake
            assert _pid(c) == first
    finally:
        eng.dispose()


def test_tools_and_switch_off_still_use_one_connection_per_request(settings, monkeypatch):
    from app.db import make_engine
    assert isinstance(make_engine(TEST_DB, serverless=True).pool, NullPool)           # tools, copy, migrations
    monkeypatch.setattr(settings, "db_reuse_connections", False)
    assert isinstance(make_engine(TEST_DB, serverless=True, reuse=True).pool, NullPool)
    # the PC keeps its normal pool
    pc = make_engine(TEST_DB, serverless=False, reuse=True)
    assert isinstance(pc.pool, QueuePool) and pc.pool._pre_ping is True


def test_a_connection_that_died_while_idle_is_replaced(settings, monkeypatch):
    from app.db import make_engine
    monkeypatch.setattr(settings, "db_ping_after_seconds", 0)   # every reused connection counts as idle
    eng = make_engine(TEST_DB, serverless=True, reuse=True)
    try:
        with eng.connect() as c:
            old = _pid(c)
        _kill(old)                                              # like Supabase closing it while the instance slept
        with eng.connect() as c:
            new = _pid(c)                                       # the request still works, on a new connection
        assert new != old
    finally:
        eng.dispose()


def test_busy_connections_are_not_pinged(settings):
    from app.db import make_engine
    eng = make_engine(TEST_DB, serverless=True, reuse=True)
    pings = []
    orig = eng.dialect.do_ping
    eng.dialect.do_ping = lambda c: pings.append(1) or orig(c)
    try:
        for _ in range(3):
            with eng.connect() as c:
                c.execute(text("SELECT 1"))
        assert pings == []                                      # used a moment ago: no extra round trip
    finally:
        eng.dialect.do_ping = orig
        eng.dispose()


def test_a_dead_connection_without_ping_fails_once_then_recovers(settings, monkeypatch):
    from app.db import make_engine
    monkeypatch.setattr(settings, "db_ping_after_seconds", 3600)
    eng = make_engine(TEST_DB, serverless=True, reuse=True)
    try:
        with eng.connect() as c:
            old = _pid(c)
        _kill(old)
        with pytest.raises(DBAPIError):
            with eng.connect() as c:
                c.execute(text("SELECT 1"))
        with eng.connect() as c:                                # thrown away; the next request is fine
            assert _pid(c) != old
    finally:
        eng.dispose()


def test_the_pool_never_opens_more_than_its_limit(settings, monkeypatch):
    from app.db import make_engine
    monkeypatch.setattr(settings, "db_max_overflow", 0)
    monkeypatch.setattr(settings, "db_pool_timeout_seconds", 1)
    eng = make_engine(TEST_DB, serverless=True, reuse=True)
    try:
        held = eng.connect()
        t = time.monotonic()
        with pytest.raises(PoolTimeout):
            eng.connect()
        assert time.monotonic() - t < 5
        held.close()
        with eng.connect() as c:                                # free again
            c.execute(text("SELECT 1"))
    finally:
        eng.dispose()


def test_an_unreachable_database_fails_quickly_and_clearly(settings):
    from sqlalchemy.engine import make_url
    from app.db import make_engine
    dead = make_url(TEST_DB).set(host="127.0.0.1", port=1)
    eng = make_engine(dead, serverless=True, reuse=True)
    t = time.monotonic()
    with pytest.raises(DBAPIError):
        with eng.connect():
            pass
    assert time.monotonic() - t < 20
    eng.dispose()


def test_supabase_certificate_checks_are_kept_with_the_pool(settings, monkeypatch, tmp_path):
    import ssl
    from app.db import DatabaseSSLError, make_engine
    url = "postgresql://u:p@db.example.supabase.co:5432/postgres"
    monkeypatch.setattr(settings, "database_ssl", "auto")
    monkeypatch.setattr(settings, "database_ssl_root_cert", None)
    with pytest.raises(DatabaseSSLError):                       # still refused without the CA file
        make_engine(url, serverless=True, reuse=True)
    cert = __import__("pathlib").Path(__file__).resolve().parents[1] / "certs" / "supabase-ca.crt"
    monkeypatch.setattr(settings, "database_ssl", "verify")
    monkeypatch.setattr(settings, "database_ssl_root_cert", str(cert))
    import app.db as db
    seen = {}
    real = db.create_engine
    monkeypatch.setattr(db, "create_engine", lambda *a, **kw: seen.update(kw) or real(*a, **kw))
    eng = make_engine(url, serverless=True, reuse=True)        # built without connecting
    ctx = seen["connect_args"]["ssl_context"]
    assert isinstance(eng.pool, QueuePool)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
