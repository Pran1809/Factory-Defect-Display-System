"""TAFE sync safety (16/12/2026), against the fake TAFE portal and the fake Anthropic server only:

  * Preview (dry run): signs in, searches (many pages, duplicates), reads details, and reports what a sync WOULD
    create / update / leave unchanged / skip - and changes NOTHING in the database. A real sync afterwards does
    exactly what the preview said.
  * The PC scheduler is off unless TAFE_SCHEDULER=true is set; debug pages are off by default and layout-only.
  * No AI call of any kind while AI translation is switched off.
  * Two manual syncs can never overlap; date ranges are checked; Continue needs TAFE credentials.

Notification numbers 9830xxxxxx-9839xxxxxx and dates in Sep-Dec 2028 / 2019 are used by no other test."""
import hashlib
import json
import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from . import fake_tafe
from .conftest import H
from .test_tafe_integration import FLAGS, _clean_fake, dm, sync, tafe  # noqa: F401  (fixtures)
from .test_translation_workflow import ai  # noqa: F401  (the fake Anthropic fixture)


def row(no, day, plant="1000", part="P-1", defect="Weld leak at the nut end", level="I", qty=2, status=""):
    return {"no": no, "type": "A1" if level == "I" else "N7", "date": dm(day), "part": part, "desc": "PIPE ASSY",
            "qty": qty, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": status,
            "defects": [defect], "whys": ["why one"]}


def fingerprint():
    """Every row of the tables a sync writes to (so 'nothing changed' is checked exactly, not only counted)."""
    from sqlalchemy import text
    from app.db import SessionLocal
    out = {}
    with SessionLocal() as db:
        for t in ("complaints", "defective_parts", "tafe_notifications", "sync_runs", "publication_events",
                  "hindi_translations", "tamil_translations", "app_settings"):
            rows = db.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all()
            out[t] = (len(rows), hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest())
    return out


def preview(admin, day_from, day_to=None, **extra):
    body = {"confirmed": True, "confirm_large": True, "date_from": day_from.isoformat(),
            "date_to": (day_to or day_from).isoformat(), **extra}
    return admin.post("/api/admin/sync/preview", json=body, headers=H)


def outcomes(p):
    return {n["notification_no"]: n["outcome"] for n in p["notifications"]}


# ---------------------------------------------------------------- preview: outcomes, nothing saved, sync agrees

def test_preview_reports_every_outcome_and_saves_nothing_then_the_sync_agrees(admin, tafe):
    day = date(2028, 9, 4)
    # two notifications that already have complaints (one will change on TAFE, one will not)
    tafe.tips1 = [row("9830000001", day, part="P-UPD", qty=2), row("9830000002", day, part="P-SAME")]
    first = sync(admin, day)
    assert first["stats"]["complaints_created"] == 2
    tafe.tips1 = [row("9830000001", day, part="P-UPD", qty=5),            # TAFE changed the quantity
                  row("9830000002", day, part="P-SAME"),                   # unchanged
                  row("9830000003", day, part="P-NEW"),                    # new: would be created
                  row("9830000004", day, part="")]                         # no part number: would be skipped
    before, hits = fingerprint(), tafe.hits
    r = preview(admin, day)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["preview"] is True and p["complete"] is True and p["error"] is None
    assert outcomes(p) == {"9830000001": "update", "9830000002": "unchanged", "9830000003": "create",
                           "9830000004": "skipped"}
    assert p["counts"] == {"create": 1, "update": 1, "unchanged": 1, "skipped": 1}
    assert p["skipped_reasons"] == {"no part number": 1}
    upd = next(n for n in p["notifications"] if n["notification_no"] == "9830000001")
    assert upd["changes"] and upd["complaint"].startswith("CMP-")
    assert p["details_read"] >= 1 and tafe.hits > hits                     # TAFE really was read
    assert fingerprint() == before                                         # ... and NOTHING was saved
    # the real sync afterwards does exactly what the preview said
    run = sync(admin, day)
    s = run["stats"]
    assert (s["complaints_created"], s["complaints_updated"], s["complaints_unchanged"], s["complaints_skipped"]) == (1, 1, 1, 1)


def test_preview_reads_every_page_and_counts_duplicates_once(admin, tafe):
    day = date(2028, 9, 8)
    tafe.page_size = 10
    tafe.duplicate_first = True                    # TAFE lists the first notification twice
    tafe.tips1 = [row(f"98310000{i:02d}", day, part=f"P-{i}") for i in range(25)]
    before = fingerprint()
    p = preview(admin, day).json()
    assert p["complete"], p["error"]
    assert p["notifications_total"] == 25 and p["counts"]["create"] == 25
    assert p["duplicates"] >= 1
    assert len({n["notification_no"] for n in p["notifications"]}) == 25     # each notification once
    assert fingerprint() == before


def test_preview_of_old_notifications_needs_the_extra_confirmation(admin, tafe):
    day = date(2019, 3, 5)
    tafe.tips1 = [row("9832000001", day, part="P-OLD")]
    before = fingerprint()
    r = admin.post("/api/admin/sync/preview", json={"confirmed": True, "date_from": day.isoformat(),
                                                     "date_to": day.isoformat()}, headers=H)
    assert r.status_code == 428 and r.json()["code"] == "confirm_large_required"
    assert r.json()["plan"]["old"] is True and "days ago" in r.json()["message"]
    p = preview(admin, day).json()                 # confirmed: an old notification would still become a draft
    assert outcomes(p) == {"9832000001": "create"}
    assert fingerprint() == before


def test_preview_shows_failed_detail_reads_as_skipped(admin, tafe):
    day = date(2028, 9, 12)
    tafe.tips1_empty = True                        # TAFE answers every "View Details" with the empty layout
    tafe.tips1 = [row("9833000001", day), row("9833000002", day)]
    before = fingerprint()
    p = preview(admin, day).json()
    assert p["counts"]["skipped"] == 2 and p["skipped_reasons"] == {"TAFE details not read yet": 2}
    assert p["details_failed"] == 2
    assert fingerprint() == before


def test_preview_with_wrong_credentials_is_a_clear_error_and_saves_nothing(admin, tafe, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "tafe_pass", "not-the-password")
    before = fingerprint()
    r = preview(admin, date(2028, 9, 14))
    assert r.status_code == 502 and r.json()["code"] == "tafe_login_failed"
    assert "did not accept the sign-in" in r.json()["message"]
    assert "not-the-password" not in r.text                                # never echoed
    assert fingerprint() == before


def test_preview_needs_confirmation_and_credentials(admin, tafe, monkeypatch):
    from app.config import get_settings
    day = date(2028, 9, 15)
    hits = tafe.hits
    r = admin.post("/api/admin/sync/preview", json={"date_from": day.isoformat(), "date_to": day.isoformat()}, headers=H)
    assert r.status_code == 428 and r.json()["code"] == "confirm_required"
    monkeypatch.setattr(get_settings(), "tafe_user", "")
    r = preview(admin, day)
    assert r.status_code == 409 and r.json()["code"] == "tafe_not_configured"
    assert tafe.hits == hits                                               # TAFE not contacted


def test_a_database_write_during_a_preview_is_refused(admin, tafe, monkeypatch):
    """The guard behind 'nothing is saved': even a programming mistake cannot write during a preview."""
    from app.db import SessionLocal
    from app.models import AppSetting
    from app.services import tafe_sync
    day = date(2028, 9, 16)
    tafe.tips1 = [row("9834000001", day)]
    real = tafe_sync._preview_outcome

    def sneaky(db, t):
        db.add(AppSetting(key="preview-wrote-this", value="x"))
        return real(db, t)
    monkeypatch.setattr(tafe_sync, "_preview_outcome", sneaky)
    before = fingerprint()
    with SessionLocal() as db, pytest.raises(tafe_sync.PreviewWrite):
        tafe_sync.preview(db, day, day)
    assert fingerprint() == before


# ---------------------------------------------------------------- scheduler, debug pages, AI switch

def test_the_scheduler_is_off_unless_switched_on(monkeypatch):
    from app.config import Settings
    from app.services import scheduler
    monkeypatch.delenv("TAFE_SCHEDULER", raising=False)
    s = Settings(_env_file=None)
    assert s.tafe_scheduler is False and s.tafe_debug_dir == ""
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "\nTAFE_SCHEDULER=false" in example and "\nTAFE_SCHEDULER=true" not in example
    monkeypatch.setenv("TAFE_USER", "vendor")
    monkeypatch.setenv("TAFE_PASS", "secret-pass")
    monkeypatch.setattr(scheduler, "get_settings", lambda: Settings(_env_file=None))
    assert scheduler.start() is False                       # credentials alone never start automatic syncs
    monkeypatch.setenv("TAFE_SCHEDULER", "true")
    assert Settings(_env_file=None).tafe_scheduler is True  # explicit opt-in still works


def test_debug_pages_are_off_by_default_and_keep_only_the_layout(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.services.tafe.client import TafeClient
    from app.services.tafe.jsf import sanitize_debug
    page = ('<html><head><script>var token="abc123secret";</script><style>.x{}</style></head><body>'
            '<!-- vendor DS1615 --><form id="f" action="/login?wmp_tv=SESSION42"><input name="user" value="vendor-name">'
            '<input type="hidden" name="javax.faces.ViewState" value="VIEWSTATE99"></form>'
            '<table id="tbl" class="rows"><tr><td>Sri Durga Engg Works</td><td>2916A01401</td><td>Weld leak 3 of 20</td></tr>'
            '</table><a href="https://example.test/report?keyid=K777">Report</a></body></html>')
    out = sanitize_debug(page)
    for secret in ("abc123secret", "DS1615", "SESSION42", "vendor-name", "VIEWSTATE99", "Sri Durga", "2916A01401",
                   "Weld leak", "K777", "example.test", "/login"):
        assert secret not in out, secret
    assert 'id="tbl"' in out and 'class="rows"' in out and 'name="user"' in out and "chars]" in out
    s = get_settings()
    monkeypatch.setattr(s, "tafe_user", "vendor")
    monkeypatch.setattr(s, "tafe_pass", "secret-pass")
    monkeypatch.setattr(s, "tafe_debug_dir", "")
    c = TafeClient()
    c.debug("odd-page", page)                               # off: nothing written anywhere
    monkeypatch.setattr(s, "tafe_debug_dir", str(tmp_path))
    for i in range(25):
        c.debug(f"odd-{i:02d}", page)
        time.sleep(0.001)
    files = list(tmp_path.glob("*.html"))
    assert 0 < len(files) <= 20
    assert all("Sri Durga" not in f.read_text(encoding="utf-8") for f in files)
    c.close()


def test_no_ai_call_of_any_kind_while_ai_translation_is_off(admin, tafe, ai, monkeypatch):
    """Every AI path of a sync - translations, the AI tidy / category step, the description estimate - and the
    manual translation buttons make NO request while AI_TRANSLATION_ENABLED is false, whatever else is on."""
    from app.config import get_settings
    from app.services.translator import TranslationError, create_message
    s = get_settings()
    for k, v in (("ai_translation_enabled", False), ("tafe_auto_ai", True), ("ai_estimate_description", True),
                 ("auto_translate", True), ("auto_approve_translations", True)):
        monkeypatch.setattr(s, k, v)
    day = date(2028, 9, 20)
    tafe.tips1 = [row("9835000001", day, part="P-AI1"), row("9835000002", day, part="P-AI2", defect="")]
    ai.requests.clear()
    run = sync(admin, day)
    assert run["status"] in ("done", "incomplete") and run["stats"]["complaints_created"] >= 1
    assert any("AI steps skipped" in line for line in run["log"])
    with pytest.raises(TranslationError):
        create_message("system", "user")                    # the only place a client is made refuses
    from app.db import SessionLocal
    from app.models import Complaint, TafeNotification
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no="9835000001").one()
        c = db.get(Complaint, n.complaint_id)
        pid, cid = n.part_id, c.id
    assert admin.post(f"/api/admin/parts/{pid}/translations/generate", json={}, headers=H).status_code == 503
    admin.post(f"/api/admin/complaints/{cid}/tafe/ai", headers=H)   # the AI tidy button: answers, but calls nothing
    assert admin.post("/api/admin/translations/retry-failed", headers=H).status_code == 503
    admin.put(f"/api/admin/parts/{pid}", json={"description": "Weld leak at the nut end, 3 of 20."}, headers=H)
    assert ai.requests == []                                # not one request reached the (fake) AI


# ---------------------------------------------------------------- no overlapping runs, dates, Continue

def _finish(run_id):
    """Leave no unfinished manual run behind (it would count as busy for the next tests)."""
    from app.db import SessionLocal
    from app.models import SyncRun
    with SessionLocal() as db:
        r = db.get(SyncRun, run_id)
        if r and r.status not in ("done", "failed"):
            r.status = "failed"
            r.error = "closed by test"
            db.commit()


def test_two_simultaneous_manual_syncs_never_both_start(admin, tafe, monkeypatch):
    from app.db import SessionLocal
    from app.services import tafe_sync
    real = tafe_sync.create_run

    def slow_create(*a, **kw):          # widen the gap between "is one running?" and "create mine"
        time.sleep(0.4)
        return real(*a, **kw)
    monkeypatch.setattr(tafe_sync, "create_run", slow_create)
    day = date(2028, 9, 24)
    gate, results = threading.Barrier(2), []

    def go():
        with SessionLocal() as db:
            gate.wait()
            try:
                results.append(("ok", tafe_sync.start_manual(db, day, day, None).id))
            except tafe_sync.SyncBusy as e:
                results.append(("busy", str(e)))
    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    kinds = sorted(k for k, _ in results)
    try:
        assert kinds == ["busy", "ok"], results
        # while that run is unfinished (the page continues it in chunks), the API refuses a second sync too
        r = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": day.isoformat(),
                                                       "date_to": day.isoformat()}, headers=H)
        assert r.status_code == 409 and r.json()["code"] == "sync_busy"
        r = preview(admin, day)
        assert r.status_code == 409
    finally:
        for k, v in results:
            if k == "ok":
                _finish(v)
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": day.isoformat(),
                                                   "date_to": day.isoformat()}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "done"          # free again once it is closed


def test_date_ranges_are_checked(admin, tafe):
    plan = lambda body: admin.post("/api/admin/sync/plan", json=body, headers=H)   # noqa: E731
    r = plan({"date_from": "2028-09-10", "date_to": "2028-09-01"})
    assert r.status_code == 422                                            # reversed
    r = plan({"date_from": "2026-02-30", "date_to": "2026-03-01"})
    assert r.status_code == 422                                            # no such date
    r = plan({"date_from": "2005-01-01", "date_to": "2005-01-31"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_dates" and "Check the year" in r.json()["message"]
    r = plan({"date_from": "2096-01-01", "date_to": "2096-01-02"})
    assert r.status_code == 422 and "future" in r.json()["message"]
    r = plan({"date_from": "2020-01-01", "date_to": "2024-01-01"})
    assert r.status_code == 422 and "1200" in r.json()["message"]          # more than one run may read
    r = plan({"date_from": "2019-03-01", "date_to": "2019-03-02"}).json()
    assert r["large"] and r["old"] and r["days"] == 2                       # old: explicit confirmation needed
    recent = date.today() - timedelta(days=2)
    r = plan({"date_from": recent.isoformat(), "date_to": recent.isoformat()}).json()
    assert r["large"] is False and r["old"] is False and r["reasons"] == []
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": "2019-03-01",
                                                   "date_to": "2019-03-02"}, headers=H)
    assert r.status_code == 428 and r.json()["code"] == "confirm_large_required"


def test_continue_without_tafe_credentials_is_refused_before_anything_changes(admin, tafe, monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import SyncRun
    from app.services.tafe_sync import start_manual
    day = date(2028, 9, 28)
    with SessionLocal() as db:
        run_id = start_manual(db, day, day, None).id
    try:
        monkeypatch.setattr(get_settings(), "tafe_pass", "")
        r = admin.post(f"/api/admin/sync/runs/{run_id}/continue", headers=H)
        assert r.status_code == 409 and r.json()["code"] == "tafe_not_configured"
        with SessionLocal() as db:
            run = db.get(SyncRun, run_id)
            assert run.status == "partial" and not run.error and run.tries == 1     # not touched
        monkeypatch.setattr(get_settings(), "tafe_pass", "secret-pass")
        r = admin.post(f"/api/admin/sync/runs/{run_id}/continue", headers=H)
        assert r.status_code == 200 and r.json()["status"] == "done"
    finally:
        _finish(run_id)
