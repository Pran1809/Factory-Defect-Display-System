"""Every notification a sync considers gets exactly ONE complaint outcome, and the run says why nothing was made:
created / updated / unchanged / skipped for a genuine reason (no part number, no date, details not read, deleted
on purpose, could not be saved). There is NO age limit: notifications months or years old become draft complaints
(the TAFE_COMPLAINT_DAYS window was removed on 16/12/2026).

The complaint step is run directly on notifications made in the pytest database (some cases - no date, a save
error - cannot come through the TAFE reader, which refuses such rows first); two tests go through the fake TAFE."""
import json
import os
from datetime import date, timedelta

import pytest

from . import fake_tafe
from .conftest import H

TODAY = date.today()
# Notifications that may stay without a complaint are dated in 2033 (outside every other test's sync dates), so a
# later sync elsewhere never turns them into complaints and changes its counts.
SOON = date(2033, 3, 1)


UNIQUE = object()


def _notification(db, no, day, *, part=UNIQUE, texts=("Weld leak",), error=None, dismissed=False, status="OPEN"):
    """By default each notification has its own part number, so it gets its own complaint (these tests are about
    the per-notification outcomes; grouping by part number is tested in test_weekly_grouping.py)."""
    from app.models import TafeNotification
    part = f"P-{no}" if part is UNIQUE else part
    n = TafeNotification(notification_no=no, tips_level="I", notification_type="A1", notification_date=day,
                         part_number=part, part_desc="PIPE ASSY", plant="1000", qty=2, uom="PC", status=status,
                         defect_texts=json.dumps(list(texts)) if texts else None, details_error=error,
                         detail=json.dumps({"_dismissed": True}) if dismissed else None)
    db.add(n)
    db.flush()
    return n


def complaints_of(db, nos):
    """The complaints the given notifications are counted in (each notification in at most one)."""
    from app.models import Complaint, TafeNotification
    ids = {n.complaint_id for n in db.query(TafeNotification).filter(TafeNotification.notification_no.in_(list(nos)))
           if n.complaint_id}
    return db.query(Complaint).filter(Complaint.id.in_(ids)).all() if ids else []


RUN_DAY = date(2031, 1, 1)   # no notification is dated here: each run's scope is exactly the numbers it lists


@pytest.fixture
def step(admin):
    """run_step(key, make, seen) -> (result, stats, log lines): the complaint step of a run whose searches listed
    exactly `seen` (so other tests' notifications are never in its scope)."""
    from app.db import SessionLocal
    from app.services import tafe_sync

    def run_step(key, make, seen):
        lines = []
        with SessionLocal() as db:
            make(db)
            run = tafe_sync.create_run(db, key, "manual", RUN_DAY, RUN_DAY, ["1000"])
            prog = json.loads(run.progress)
            prog["seen"] = list(seen)
            run.progress = json.dumps(prog)
            db.commit()
            stats = {}
            result = tafe_sync._unit_complaints(db, run, stats, lines.append)
            # only this step of the synthetic run is tested: close the run, or it would count as a manual sync
            # still in progress (busy_run) and block every later sync for STALE_MINUTES
            run.status = "done"
            db.commit()
        return result, stats, lines
    yield run_step


def outcome_total(r):
    return r["created"] + r["updated"] + r["unchanged"] + r["history"] + r["skipped_other"] + r["failed"]


@pytest.mark.parametrize("ago", [200, 2 * 365, 5 * 365], ids=["months-old", "two-years-old", "five-years-old"])
def test_old_notifications_become_draft_complaints(step, ago):
    """The 16/12/2026 case: 7 notifications read correctly but all old -> they must ALL become draft complaints."""
    from app.db import SessionLocal
    from app.models import Complaint
    old = TODAY - timedelta(days=ago)
    nos = [f"99{ago:04d}00{i}" for i in range(7)]

    def make(db):
        for no in nos:
            _notification(db, no, old)
    r, stats, log = step(f"t-old-{ago}", make, nos)
    assert (r["considered"], r["created"], r["history"], r["skipped_other"]) == (7, 7, 0, 0)
    assert r["message"] == "" and stats["complaints_created"] == 7 and "history_only" not in stats
    assert any("7 notification(s) considered: 7 created, 0 updated, 0 unchanged, 0 skipped" in line for line in log)
    with SessionLocal() as db:   # drafts only: an import never publishes anything
        made = complaints_of(db, nos)
        assert len(made) == 7 and {c.status_code for c in made} == {"draft"}
        assert {c.complaint_type for c in made} == {"multiple"}      # the sync never makes single-part complaints


def test_repeating_an_old_import_never_duplicates(step):
    from app.db import SessionLocal
    from app.models import Complaint
    old = TODAY - timedelta(days=3 * 365)
    nos = ["9890000001", "9890000002"]

    def make(db):
        for no in nos:
            _notification(db, no, old)
    first, _, _ = step("t-old-repeat-1", make, nos)
    second, _, _ = step("t-old-repeat-2", lambda db: None, nos)
    third, _, _ = step("t-old-repeat-3", lambda db: None, nos)
    assert first["created"] == 2
    assert (second["created"], second["unchanged"]) == (0, 2) and (third["created"], third["unchanged"]) == (0, 2)
    with SessionLocal() as db:
        assert len(complaints_of(db, nos)) == 2


def test_mixed_eligible_ineligible_and_every_reason_counted_once(step, monkeypatch):
    from app.services import tafe_groups
    day = SOON
    old = TODAY - timedelta(days=90)   # old, but still a complaint: age is never a reason to skip
    real_place = tafe_groups.place

    def make(db):
        _notification(db, "9910000001", day)                                   # created
        _notification(db, "9910000002", day)                                   # created
        _notification(db, "9910000003", old)                                   # created (90 days old)
        _notification(db, "9910000004", day, part=None)                        # no part number
        _notification(db, "9910000005", None)                                  # no date (listed by this run)
        _notification(db, "9910000006", day, texts=None, error="empty page")   # details not read
        _notification(db, "9910000007", day, dismissed=True)                   # deleted on purpose
        _notification(db, "9910000008", day)                                   # save fails

    def place(db, key, notes, stats):
        if any(n.notification_no == "9910000008" for n in notes):
            raise ValueError("bad value")
        return real_place(db, key, notes, stats)
    monkeypatch.setattr(tafe_groups, "place", place)
    r, stats, log = step("t-mixed", make, [f"991000000{i}" for i in range(1, 9)])
    assert r["considered"] == 8 == outcome_total(r)                          # every notification: one outcome
    assert (r["created"], r["history"], r["skipped_other"], r["failed"]) == (3, 0, 4, 1)   # failed: apart from skips
    assert r["skipped"] == {"no_part_number": 1, "no_date": 1, "deleted": 1, "no_details": 1}
    assert r["message"] == ("4 notifications skipped: 1 no part number, 1 no notification date, "
                            "1 complaint deleted on purpose before, 1 TAFE details not read yet. "
                            "1 could not be saved (error).")
    assert (stats["complaints_skipped"], stats["complaints_failed"], stats["complaints_considered"]) == (4, 1, 8)
    assert any("9910000008" in line and "could not be saved: ValueError: bad value" in line for line in log)
    from app.db import SessionLocal
    from app.models import Complaint
    with SessionLocal() as db:   # the failed one did not stop the others, and left nothing half-saved
        assert len(complaints_of(db, ["9910000001"])) == 1
        assert complaints_of(db, ["9910000008"]) == []
        assert db.query(Complaint).filter_by(group_key="P-9910000008").count() == 0


def test_existing_complaints_are_updated_or_unchanged_and_never_duplicated(step):
    from app.db import SessionLocal
    from app.models import Complaint, TafeNotification
    day = SOON + timedelta(days=1)

    def make(db):
        _notification(db, "9920000001", day)
        _notification(db, "9920000002", day)
    nos = ["9920000001", "9920000002"]
    first, _, _ = step("t-existing-1", make, nos)
    assert first["created"] == 2
    with SessionLocal() as db:   # TAFE changes one of them; the other stays as it was
        db.query(TafeNotification).filter_by(notification_no="9920000001").one().qty = 5   # TAFE changed the quantity
        db.commit()
    second, stats, _ = step("t-existing-2", lambda db: None, nos)
    assert (second["considered"], second["created"], second["updated"], second["unchanged"]) == (2, 0, 1, 1)
    assert second["message"] == "" and stats["complaints_unchanged"] == 1
    with SessionLocal() as db:
        assert len(complaints_of(db, ["9920000001", "9920000002"])) == 2


def test_an_old_existing_complaint_is_updated_when_tafe_changes_it(step):
    from app.db import SessionLocal
    from app.models import TafeNotification
    old = TODAY - timedelta(days=400)
    first, _, _ = step("t-old-existing-1", lambda db: _notification(db, "9930000001", old), ["9930000001"])
    assert first["created"] == 1
    with SessionLocal() as db:
        db.query(TafeNotification).filter_by(notification_no="9930000001").one().qty = 5
        db.commit()
    second, _, _ = step("t-old-existing-2", lambda db: None, ["9930000001"])
    assert (second["created"], second["updated"], second["unchanged"]) == (0, 1, 0)


def test_missing_details_are_skipped_until_read(step):
    day = SOON + timedelta(days=2)

    def make(db):
        _notification(db, "9940000001", day, texts=None, error="TAFE showed an empty TIPS I details page")
        _notification(db, "9940000002", day, texts=None, error="TAFE's details had no defect text")   # page read
    r, _, _ = step("t-details", make, ["9940000001", "9940000002"])
    assert (r["created"], r["skipped"]) == (1, {"no_details": 1})
    assert r["message"] == "1 notification skipped: 1 TAFE details not read yet."


def test_an_old_tafe_complaint_days_setting_is_ignored(step, monkeypatch):
    """A .env from before 16/12/2026 may still say TAFE_COMPLAINT_DAYS=45: it must not bring the limit back."""
    from app.config import Settings
    monkeypatch.setenv("TAFE_COMPLAINT_DAYS", "45")
    assert not hasattr(Settings(), "tafe_complaint_days")

    def make(db):
        for i, ago in enumerate((5, 60, 300)):
            _notification(db, f"9950000{i}", TODAY - timedelta(days=ago))
    r, _, _ = step("t-ignored-setting", make, [f"9950000{i}" for i in range(3)])
    assert (r["created"], r["history"]) == (3, 0)


# ---------------------------------------------------------------- end to end through the fake TAFE

@pytest.fixture(scope="module")
def tafe(admin):
    from app.config import get_settings
    server, url = fake_tafe.start()
    keys = ("TAFE_URL", "TAFE_USER", "TAFE_PASS", "TAFE_AUTO_AI", "TAFE_DEBUG_DIR")
    old = {k: os.environ.get(k) for k in keys}
    os.environ.update({"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                       "TAFE_DEBUG_DIR": ""})
    get_settings.cache_clear()
    st = fake_tafe.STATE
    yield st
    st.tips1, st.tips2 = [], []
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()


def _row(no, day, plant, level="I"):
    return {"no": no, "type": "A1", "date": day.strftime("%d/%m/%Y"), "part": f"P-{no}", "desc": f"PIPE {no[-2:]}",
            "qty": 1, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "",
            "defects": [f"defect {no}"], "whys": ["why"]}


def test_a_sync_of_old_dates_creates_draft_complaints(admin, tafe):
    """The run 15 case (16/12/2026): 7 notifications read correctly from old dates -> 7 draft complaints."""
    old = TODAY - timedelta(days=250)
    tafe.tips1 = [_row(f"996000000{i}", old, "1000" if i < 4 else "1030") for i in range(7)]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                    "date_from": old.isoformat(), "date_to": old.isoformat()},
                     headers=H).json()
    tafe.tips1 = []
    assert run["status"] == "done", run.get("error")
    c = next(s for s in run["steps"] if s["kind"] == "complaints")
    assert (c["considered"], c["created"], c["history"], c["skipped_other"]) == (7, 7, 0, 0)
    assert c["message"] == "" and run["stats"]["complaints_created"] == 7
    again = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,   # same dates again
                                                      "date_from": old.isoformat(), "date_to": old.isoformat()},
                       headers=H).json()
    c2 = next(s for s in again["steps"] if s["kind"] == "complaints")
    assert (c2["considered"], c2["created"], c2["unchanged"]) == (7, 0, 7)   # no duplicates
    from app.db import SessionLocal
    from app.models import Complaint
    with SessionLocal() as db:
        made = complaints_of(db, [f"996000000{i}" for i in range(7)])
        assert len(made) == 7 and {c.status_code for c in made} == {"draft"}


def test_a_sync_with_recent_and_old_notifications(admin, tafe):
    recent, old = TODAY - timedelta(days=41), TODAY - timedelta(days=48)   # either side of the old 45-day line
    tafe.tips1 = [_row("9970000001", recent, "1000"), _row("9970000002", recent, "1030"), _row("9970000003", old, "1000")]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                    "date_from": old.isoformat(), "date_to": recent.isoformat()},
                     headers=H).json()
    tafe.tips1 = []
    assert run["status"] == "done", run.get("error")
    c = next(s for s in run["steps"] if s["kind"] == "complaints")
    assert (c["considered"], c["created"], c["history"], c["skipped_other"]) == (3, 3, 0, 0)
    assert c["message"] == ""
