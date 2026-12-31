"""The TAFE login: an administrator can change it, it is stored encrypted, and nothing ever shows it."""
import json
import logging
import os
from datetime import datetime

import pytest

from . import fake_tafe
from .conftest import H

ADMIN_PASSWORD = "Plant#Quality26"
NEW_USER, NEW_PASS = "new-vendor-77", "N3w-Tafe-Pass!"
URL = "/api/admin/tafe-login"
ROWS = ("tafe_login", "tafe_login_rejected", "tafe_login_tries")


def wipe():
    from app.db import SessionLocal
    from app.models import AppSetting, SyncRun
    with SessionLocal() as db:
        for k in ROWS:
            row = db.get(AppSetting, k)
            if row:
                db.delete(row)
        db.query(SyncRun).filter(SyncRun.run_key.like("schedule-203109%")).delete(synchronize_session=False)
        db.commit()


def setting(key):
    from app.db import SessionLocal
    from app.models import AppSetting
    with SessionLocal() as db:
        row = db.get(AppSetting, key)
        return row.value if row else None


@pytest.fixture
def tafe(admin, monkeypatch):
    from app.config import get_settings
    from app.routers.sync import admin_password_throttle
    server, url = fake_tafe.start()
    st = fake_tafe.STATE
    old = st.user, st.password
    for k, v in {"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                 "TAFE_DEBUG_DIR": ""}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    admin_password_throttle._fails.clear()
    wipe()
    yield st
    st.user, st.password = old
    server.shutdown()
    wipe()
    monkeypatch.undo()
    get_settings.cache_clear()


def change(c, user=NEW_USER, password=NEW_PASS, admin_password=ADMIN_PASSWORD):
    return c.put(URL, json={"username": user, "password": password, "admin_password": admin_password}, headers=H)


def sync(c):
    return c.post("/api/admin/sync/start", json={"confirmed": True, "days": 1}, headers=H).json()


def test_change_is_encrypted_used_by_the_sync_and_never_shown(admin, tafe, caplog):
    caplog.set_level(logging.DEBUG)
    assert admin.get("/api/admin/sync/status", headers=H).json()["login"]["source"] == "server"
    tafe.user, tafe.password = NEW_USER, NEW_PASS          # changed on the TAFE website
    r = change(admin, user=f"  {NEW_USER} ")
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "app" and r.json()["changed_by"] == "admin" and r.json()["changed_at"]
    stored = setting("tafe_login")
    assert NEW_USER not in stored and NEW_PASS not in stored
    run = sync(admin)                                       # the server settings still hold the OLD login
    assert run["status"] == "done", run["log"]
    status = admin.get("/api/admin/sync/status", headers=H)
    everything = r.text + status.text + json.dumps(run) + caplog.text + admin.get("/api/admin/sync/runs", headers=H).text
    assert NEW_USER not in everything and NEW_PASS not in everything and stored not in everything
    assert ADMIN_PASSWORD not in caplog.text


def test_there_is_no_way_to_read_it(admin, tafe):
    for method in ("GET", "POST", "PATCH", "DELETE"):
        assert admin.request(method, URL, headers=H).status_code in (404, 405)


def test_a_login_tafe_refuses_is_not_saved_and_the_old_one_stays(admin, tafe):
    tafe.user, tafe.password = NEW_USER, NEW_PASS
    assert change(admin).status_code == 200
    before = setting("tafe_login")
    r = change(admin, password="Wrong-One-1")
    assert r.status_code == 400 and r.json()["code"] == "tafe_login_rejected" and "2 more tries" in r.json()["message"]
    assert "Wrong-One-1" not in r.text and setting("tafe_login") == before
    assert sync(admin)["status"] == "done"


def test_three_refused_logins_then_wait_even_with_the_right_one(admin, tafe):
    for _ in range(3):
        assert change(admin, password="bad").status_code == 400
    hits = tafe.hits
    r = change(admin, "vendor", "secret-pass")
    assert r.status_code == 429 and tafe.hits == hits       # TAFE is not contacted at all


def test_own_admin_password_is_needed(admin, tafe):
    hits = tafe.hits
    for _ in range(5):
        r = change(admin, "vendor", "secret-pass", admin_password="not-mine")
        assert r.status_code == 400 and r.json()["code"] == "wrong_password"
    assert change(admin, "vendor", "secret-pass").status_code == 429
    assert tafe.hits == hits and setting("tafe_login") is None


def test_signed_in_administrators_only(app_client, admin, tafe):
    from fastapi.testclient import TestClient
    from app.main import app
    stranger = TestClient(app)
    assert change(stranger).status_code == 401
    assert admin.put(URL, json={"username": "a", "password": "b", "admin_password": "c"}).status_code == 403   # CSRF header


def test_validation_errors_do_not_echo_what_was_typed(admin, tafe):
    r = admin.put(URL, json={"username": NEW_USER, "password": "x" * 201, "admin_password": ADMIN_PASSWORD}, headers=H)
    assert r.status_code == 422
    assert NEW_USER not in r.text and "xxx" not in r.text and ADMIN_PASSWORD not in r.text
    assert change(admin, user="   ").status_code == 422


def test_unreachable_tafe_saves_nothing_and_is_not_counted_as_a_wrong_login(admin, tafe, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "tafe_url", "http://127.0.0.1:9")
    r = change(admin)
    assert r.status_code == 502 and setting("tafe_login") is None and setting("tafe_login_tries") is None


def test_not_during_a_sync(admin, tafe):
    from datetime import date
    from app.db import SessionLocal
    from app.models import SyncRun
    from app.services.tafe_sync import start_manual
    with SessionLocal() as db:
        run_id = start_manual(db, date(2031, 9, 1), date(2031, 9, 1), None).id
    try:
        r = change(admin, "vendor", "secret-pass")
        assert r.status_code == 409 and r.json()["code"] == "sync_busy"
    finally:
        with SessionLocal() as db:
            db.delete(db.get(SyncRun, run_id))
            db.commit()


def test_a_changed_key_is_a_clear_error_and_never_falls_back_to_the_old_login(admin, tafe, monkeypatch):
    from app.config import get_settings
    assert change(admin, "vendor", "secret-pass").status_code == 200
    monkeypatch.setattr(get_settings(), "tafe_cred_key", "another-key-" * 4)
    hits = tafe.hits
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "days": 1}, headers=H)
    assert r.status_code == 409 and r.json()["code"] == "tafe_login_unreadable" and tafe.hits == hits
    assert "TAFE_CRED_KEY" in admin.get("/api/admin/sync/status", headers=H).json()["login"]["problem"]
    assert change(admin, "vendor", "secret-pass").status_code == 200     # entering it again repairs it
    assert sync(admin)["status"] == "done"


def test_vercel_needs_the_key(admin, tafe, monkeypatch):
    from app.config import ConfigurationError, Settings
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("TAFE_CRED_KEY")
    for value in (None, "too-short"):
        with pytest.raises(ConfigurationError) as e:
            Settings(_env_file=None, tafe_cred_key=value).resolved_tafe_cred_key()
        assert "TAFE_CRED_KEY" in str(e.value) and "too-short" not in str(e.value)


def test_without_the_key_the_page_explains_and_nothing_reaches_tafe(admin, tafe, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "tafe_cred_key", "too-short")
    login = admin.get("/api/admin/sync/status", headers=H).json()["login"]
    assert login["can_change"] is False and "TAFE_CRED_KEY" in login["cannot_change_reason"]
    hits = tafe.hits
    assert change(admin).status_code == 503 and tafe.hits == hits


def test_auto_sync_pauses_after_a_refusal_and_starts_again_with_a_new_login(admin, tafe):
    from app.db import SessionLocal
    from app.services.tafe_sync import scheduled_tick
    assert change(admin, "vendor", "secret-pass").status_code == 200
    tafe.user, tafe.password = NEW_USER, NEW_PASS           # someone changed it on TAFE
    sunday = datetime(2031, 9, 7, 17, 5)
    with SessionLocal() as db:
        run = scheduled_tick(db, now=sunday)
        assert run.status == "failed" and "did not accept" in run.error
    assert admin.get("/api/admin/sync/status", headers=H).json()["login"]["paused"] is True
    hits = tafe.hits
    from app.models import SyncRun
    with SessionLocal() as db:
        r = db.get(SyncRun, run.id)
        r.finished_at = datetime(2020, 1, 1)                # the usual retry would be due now
        db.commit()
        assert scheduled_tick(db, now=sunday.replace(hour=18)).tries == 1
        assert scheduled_tick(db, now=sunday.replace(day=14)) is None
    assert tafe.hits == hits                                # the wrong password was not sent again
    assert change(admin).status_code == 200
    assert admin.get("/api/admin/sync/status", headers=H).json()["login"]["paused"] is False
    with SessionLocal() as db:
        assert scheduled_tick(db, now=sunday.replace(hour=18)).status == "done"


def test_works_with_no_login_in_the_server_settings(admin, tafe):
    from app.config import get_settings
    os.environ["TAFE_USER"] = os.environ["TAFE_PASS"] = ""
    get_settings.cache_clear()
    st = admin.get("/api/admin/sync/status", headers=H).json()
    assert st["configured"] is False and st["login"]["set"] is False
    assert change(admin, "vendor", "secret-pass").status_code == 200
    assert sync(admin)["status"] == "done"
