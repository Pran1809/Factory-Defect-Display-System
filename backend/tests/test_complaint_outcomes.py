"""Every notification a sync considers gets exactly ONE complaint outcome, and the run says why nothing was made:
created / updated / unchanged / retained as history (older than the complaint window) / skipped for a reason
(no part number, no date, details not read, deleted on purpose, could not be saved). The window is always the
configured TAFE_COMPLAINT_DAYS.

The complaint step is run directly on notifications made in the pytest database (some cases - no date, a save
error - cannot come through the TAFE reader, which refuses such rows first); two tests go through the fake TAFE."""
import json
import os
from datetime import date, timedelta

import pytest

from . import fake_tafe
from .conftest import H

TODAY = date.today()
# "Recent" notifications that may stay without a complaint are dated in 2033 (inside any complaint window, outside
# every other test's sync dates), so a later sync elsewhere never turns them into complaints and changes its counts.
SOON = date(2033, 3, 1)


def _notification(db, no, day, *, part="P-1", texts=("Weld leak",), error=None, dismissed=False, status="OPEN"):
    from app.models import TafeNotification
    n = TafeNotification(notification_no=no, tips_level="I", notification_type="A1", notification_date=day,
                         part_number=part, part_desc="PIPE ASSY", plant="1000", qty=2, uom="PC", status=status,
                         defect_texts=json.dumps(list(texts)) if texts else None, details_error=error,
                         detail=json.dumps({"_dismissed": True}) if dismissed else None)
    db.add(n)
    db.flush()
    return n


RUN_DAY = date(2031, 1, 1)   # no notification is dated here: each run's scope is exactly the numbers it lists


@pytest.fixture
def step(admin):
    """run_step(key, make, seen, days=None) -> (result, stats, log lines): the complaint step of a run whose
    searches listed exactly `seen` (so other tests' notifications are never in its scope)."""
    from app.config import get_settings
    from app.db import SessionLocal
    from app.services import tafe_sync
    s = get_settings()
    keep = s.tafe_complaint_days

    def run_step(key, make, seen, days=None):
        if days is not None:
            s.tafe_complaint_days = days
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
        return result, stats, lines
    yield run_step
    s.tafe_complaint_days = keep


def outcome_total(r):
    return r["created"] + r["updated"] + r["unchanged"] + r["history"] + r["skipped_other"]


def test_all_notifications_older_than_the_window_are_history(step):
    old = TODAY - timedelta(days=200)

    def make(db):
        for i in range(7):
            _notification(db, f"990000000{i}", old)
    r, stats, log = step("t-all-old", make, [f"990000000{i}" for i in range(7)])
    assert (r["considered"], r["created"], r["history"], r["skipped_other"]) == (7, 0, 7, 0)
    assert r["message"] == ("7 notifications skipped: 7 older than the 45-day complaint window. "
                            "Retained as historical notifications.")
    assert r["message"] in log and stats["history_only"] == 7 and stats["complaints_created"] == 0
    assert any("7 notification(s) considered: 0 created, 0 updated, 0 unchanged, 7 retained as history, "
               "0 skipped for other reasons" in line for line in log)


def test_mixed_eligible_ineligible_and_every_reason_counted_once(step, monkeypatch):
    from app.services import tafe_complaints, tafe_sync
    day = SOON
    old = TODAY - timedelta(days=90)
    real_apply = tafe_complaints.apply_notification

    def make(db):
        _notification(db, "9910000001", day)                                   # created
        _notification(db, "9910000002", day)                                   # created
        _notification(db, "9910000003", old)                                   # history
        _notification(db, "9910000004", day, part=None)                        # no part number
        _notification(db, "9910000005", None)                                  # no date (listed by this run)
        _notification(db, "9910000006", day, texts=None, error="empty page")   # details not read
        _notification(db, "9910000007", day, dismissed=True)                   # deleted on purpose
        _notification(db, "9910000008", day)                                   # save fails

    def apply(db, n, c=tafe_complaints._LOOKUP):
        if n.notification_no == "9910000008":
            raise ValueError("bad value")
        return real_apply(db, n, c)
    monkeypatch.setattr(tafe_sync, "apply_notification", apply)
    r, stats, log = step("t-mixed", make, [f"991000000{i}" for i in range(1, 9)])
    assert r["considered"] == 8 == outcome_total(r)                          # every notification: one outcome
    assert (r["created"], r["history"], r["skipped_other"]) == (2, 1, 5)
    assert r["skipped"] == {"no_part_number": 1, "no_date": 1, "older_than_window": 1, "deleted": 1,
                            "no_details": 1, "failed": 1}
    assert r["message"].startswith("6 notifications skipped: 1 no part number, 1 no notification date, "
                                   "1 older than the 45-day complaint window, 1 complaint deleted on purpose before, "
                                   "1 TAFE details not read yet, 1 could not be saved (error).")
    assert "The 1 older one(s) are retained as historical notifications." in r["message"]
    assert any("9910000008 could not be saved: ValueError: bad value" in line for line in log)
    from app.db import SessionLocal
    from app.models import Complaint
    with SessionLocal() as db:   # the failed one did not stop the others, and left nothing half-saved
        assert db.query(Complaint).filter_by(notification_no="9910000001").count() == 1
        assert db.query(Complaint).filter_by(notification_no="9910000008").count() == 0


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
        assert db.query(Complaint).filter(Complaint.notification_no.in_(["9920000001", "9920000002"])).count() == 2


def test_an_existing_complaint_is_kept_up_to_date_even_when_older_than_the_window(step):
    """The window decides only NEW complaints: one that already exists is still updated from TAFE."""
    from app.db import SessionLocal
    from app.models import TafeNotification
    old = TODAY - timedelta(days=30)
    first, _, _ = step("t-old-existing-1", lambda db: _notification(db, "9930000001", old), ["9930000001"], days=60)
    assert first["created"] == 1
    with SessionLocal() as db:
        db.query(TafeNotification).filter_by(notification_no="9930000001").one().qty = 5
        db.commit()
    second, _, _ = step("t-old-existing-2", lambda db: None, ["9930000001"], days=10)   # now outside a 10-day window
    assert (second["updated"], second["history"]) == (1, 0)


def test_missing_details_are_skipped_until_read(step):
    day = SOON + timedelta(days=2)

    def make(db):
        _notification(db, "9940000001", day, texts=None, error="TAFE showed an empty TIPS I details page")
        _notification(db, "9940000002", day, texts=None, error="TAFE's details had no defect text")   # page read
    r, _, _ = step("t-details", make, ["9940000001", "9940000002"])
    assert (r["created"], r["skipped"]) == (1, {"no_details": 1})
    assert r["message"] == "1 notification skipped: 1 TAFE details not read yet."


@pytest.mark.parametrize("days, created, history", [(10, 1, 2), (100, 2, 1), (400, 3, 0)])
def test_the_configured_window_is_used(step, days, created, history):
    def make(db):
        for i, ago in enumerate((5, 60, 300)):   # left-overs are older than 45 days: history in any other run
            _notification(db, f"995{days:03d}000{i}", TODAY - timedelta(days=ago))
    r, stats, _ = step(f"t-window-{days}", make, [f"995{days:03d}000{i}" for i in range(3)], days=days)
    assert (r["created"], r["history"], r["window_days"], stats["complaint_days"]) == (created, history, days, days)
    if history:
        assert f"older than the {days}-day complaint window" in r["message"]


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
    return {"no": no, "type": "A1", "date": day.strftime("%d/%m/%Y"), "part": f"P-{no[-2:]}", "desc": f"PIPE {no[-2:]}",
            "qty": 1, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "",
            "defects": [f"defect {no}"], "whys": ["why"]}


def test_a_sync_of_old_dates_reports_why_no_complaint_was_made(admin, tafe):
    """The run 15 case (16/12/2026): 7 notifications read correctly, all older than the window -> 0 created, and
    now the run says so."""
    old = TODAY - timedelta(days=250)
    tafe.tips1 = [_row(f"996000000{i}", old, "1000" if i < 4 else "1030") for i in range(7)]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                    "date_from": old.isoformat(), "date_to": old.isoformat()},
                     headers=H).json()
    tafe.tips1 = []
    assert run["status"] == "done", run.get("error")
    c = next(s for s in run["steps"] if s["kind"] == "complaints")
    assert (c["considered"], c["created"], c["history"]) == (7, 0, 7)
    msg = "7 notifications skipped: 7 older than the 45-day complaint window. Retained as historical notifications."
    assert c["message"] == msg and any(msg in line for line in run["log"])
    assert run["stats"]["history_only"] == 7 and run["stats"]["complaints_created"] == 0


def test_a_sync_with_recent_and_old_notifications(admin, tafe):
    recent, old = TODAY - timedelta(days=41), TODAY - timedelta(days=48)   # either side of the 45-day line
    tafe.tips1 = [_row("9970000001", recent, "1000"), _row("9970000002", recent, "1030"), _row("9970000003", old, "1000")]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                    "date_from": old.isoformat(), "date_to": recent.isoformat()},
                     headers=H).json()
    tafe.tips1 = []
    assert run["status"] == "done", run.get("error")
    c = next(s for s in run["steps"] if s["kind"] == "complaints")
    assert (c["considered"], c["created"], c["history"], c["skipped_other"]) == (3, 2, 1, 0)
    assert c["message"] == ("1 notification skipped: 1 older than the 45-day complaint window. "
                            "Retained as historical notifications.")
