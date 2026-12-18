"""The Sync page's figures (16/12/2026): every notification of a run has exactly ONE final outcome, and the totals
always add up, also after Retry:

  listed      = new + existing        (each notification once; duplicates = extra rows TAFE showed, counted apart)
  considered  = created + updated + unchanged + skipped + failed to save

Runs saved before these figures existed keep showing what they stored then ("detailed" is false for them).
Dates are in 2029 / 2030, which no other test uses."""
import json
import os
from datetime import date

import pytest

from . import fake_tafe
from .conftest import H


def dm(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def row(no, day, plant, level="I"):
    return {"no": no, "type": "A1" if level == "I" else "N7", "date": dm(day), "part": f"P-{no[-3:]}",
            "desc": "PIPE ASSY", "qty": 2, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "",
            "defects": [f"defect {no}"], "whys": ["why one"]}


@pytest.fixture(scope="module")
def tafe(admin):
    from app.config import get_settings
    server, url = fake_tafe.start()
    keys = ("TAFE_URL", "TAFE_USER", "TAFE_PASS", "TAFE_AUTO_AI", "TAFE_DEBUG_DIR", "TAFE_UNIT_TRIES")
    old = {k: os.environ.get(k) for k in keys}
    os.environ.update({"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                       "TAFE_DEBUG_DIR": "", "TAFE_UNIT_TRIES": "2"})
    get_settings.cache_clear()
    st = fake_tafe.STATE
    yield st
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()


@pytest.fixture(autouse=True)
def _clean(tafe):
    def reset():
        tafe.tips1, tafe.tips2 = [], []
        tafe.duplicate_first = tafe.tips1_empty = False
    reset()
    yield
    reset()


def sync(admin, day):
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                  "date_from": day.isoformat(), "date_to": day.isoformat()}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def reconciles(s):
    assert s["listed"] == s["unique_notifications"] == s["new_notifications"] + s["existing_notifications"]
    assert s["complaints_considered"] == (s["complaints_created"] + s["complaints_updated"] + s["complaints_unchanged"]
                                          + s["complaints_skipped"] + s["complaints_failed"])


def search(run, plant, level):
    return next(x for x in run["steps"] if x["kind"] == "tips" and x["plant"] == plant and x["level"] == level)


# ---------------------------------------------------------------- through the fake TAFE

def test_new_existing_and_duplicates_are_counted_apart(admin, tafe):
    day = date(2029, 3, 5)
    # 1) one notification stored by an earlier sync -> "existing" the next time
    tafe.tips1 = [row("4090000001", day, "1000")]
    first = sync(admin, day)
    assert first["detailed"] and first["stats"]["new_notifications"] == 1
    # 2) the next sync: the stored one again, two new ones; TAFE shows the first row twice (duplicate_first) and
    #    lists 4090000003 in TIPS I AND TIPS II (a repeat across searches)
    tafe.tips1 = [row("4090000001", day, "1000"), row("4090000002", day, "1000"), row("4090000003", day, "1000")]
    tafe.tips2 = [row("4090000003", day, "1000", level="II")]
    tafe.duplicate_first = True
    run = sync(admin, day)
    s = run["stats"]
    assert run["status"] == "done", run.get("error")
    assert (s["listed"], s["unique_notifications"], s["new_notifications"], s["existing_notifications"],
            s["duplicates"]) == (3, 3, 2, 1, 2)
    t1, t2 = search(run, "1000", "I"), search(run, "1000", "II")
    assert (t1["found"], t1["new"], t1["existing"], t1["repeats"], t1["duplicates"]) == (3, 2, 1, 0, 1)
    assert (t2["found"], t2["new"], t2["existing"], t2["repeats"]) == (1, 0, 0, 1)
    assert (s["complaints_considered"], s["complaints_created"], s["complaints_unchanged"]) == (3, 2, 1)
    reconciles(s)
    assert any("run totals: 3 notification(s) considered: 2 created, 0 updated, 1 unchanged, 0 skipped, "
               "0 failed to save" in line for line in run["log"])


def test_retry_keeps_one_outcome_per_notification(admin, tafe):
    """Details that TAFE answered empty -> skipped; Retry reads them -> created. The run counts each notification
    once (it used to add the second pass on top of the first)."""
    day = date(2029, 4, 9)
    tafe.tips1 = [row("4090000101", day, "1000"), row("4090000102", day, "1000")]
    tafe.tips1_empty = True                      # every TIPS I "View Details" answers with the empty popup
    run = sync(admin, day)
    s = run["stats"]
    assert run["status"] in ("incomplete", "failed")
    assert (s["complaints_considered"], s["complaints_created"], s["complaints_skipped"]) == (2, 0, 2)
    assert s["skipped_reasons"] == {"no_details": 2}
    reconciles(s)
    tafe.tips1_empty = False
    again = admin.post(f"/api/admin/sync/runs/{run['id']}/continue", headers=H).json()
    s2 = again["stats"]
    assert again["status"] == "done", again.get("error")
    assert (s2["complaints_considered"], s2["complaints_created"], s2["complaints_skipped"],
            s2["complaints_unchanged"]) == (2, 2, 0, 0)
    assert (s2["listed"], s2["new_notifications"], s2["existing_notifications"], s2["duplicates"]) == (2, 2, 0, 0)
    reconciles(s2)
    # the run history shows the same figures as the run itself
    listed = admin.get("/api/admin/sync/runs", headers=H).json()
    mine = next(r for r in listed if r["id"] == run["id"])
    assert mine["stats"]["complaints_created"] == 2 and mine["detailed"]


def test_failed_to_save_is_counted_apart_from_skips(admin, tafe, monkeypatch):
    from app.services import tafe_groups
    real = tafe_groups.place
    day = date(2029, 5, 14)
    tafe.tips1 = [row("4090000201", day, "1000"), row("4090000202", day, "1000")]   # two parts: two complaints

    def place(db, key, notes, stats):
        if any(n.notification_no == "4090000202" for n in notes):
            raise ValueError("bad value")
        return real(db, key, notes, stats)
    monkeypatch.setattr(tafe_groups, "place", place)
    run = sync(admin, day)
    s = run["stats"]
    assert (s["complaints_created"], s["complaints_failed"], s["complaints_skipped"], s["skipped_reasons"]) == (1, 1, 0, {})
    reconciles(s)
    step = next(x for x in run["steps"] if x["kind"] == "complaints")
    assert (step["failed"], step["skipped_other"], step["skipped"]) == (1, 0, {})
    assert step["message"] == "1 could not be saved (error)."


# ---------------------------------------------------------------- the rules themselves

def test_merge_outcomes():
    from app.services.tafe_sync import merge_outcomes
    first = {"A": "created", "B": "no_details", "C": "failed", "D": "unchanged", "E": "updated"}
    later = {"A": "unchanged", "B": "created", "C": "created", "D": "updated", "E": "unchanged", "F": "no_part_number"}
    assert merge_outcomes(first, later) == {"A": "created", "B": "created", "C": "created", "D": "updated",
                                            "E": "updated", "F": "no_part_number"}
    assert merge_outcomes({"A": "created"}, {"A": "updated"}) == {"A": "created"}


def test_run_totals_reconcile():
    from app.services.tafe_sync import run_totals
    prog = {"units": [{"kind": "tips"}, {"kind": "tips"}, {"kind": "resp"}, {"kind": "complaints"}],
            "results": {"0": {"duplicates": 1, "repeats": 0}, "1": {"duplicates": 0, "repeats": 2}, "2": {"found": 9}},
            "first_unit": {"N1": 0, "N2": 0, "N3": 1}, "new_nos": ["N1", "N3", "OTHER"],
            "outcomes": {"N1": "created", "N2": "unchanged", "N3": "failed", "OLD": "no_details"}}
    t = run_totals(prog)
    assert (t["listed"], t["unique_notifications"], t["new_notifications"], t["existing_notifications"],
            t["duplicates"]) == (3, 3, 2, 1, 3)
    assert (t["complaints_considered"], t["complaints_created"], t["complaints_unchanged"], t["complaints_failed"],
            t["complaints_skipped"], t["skipped_reasons"]) == (4, 1, 1, 1, 1, {"no_details": 1})
    reconciles(t)


def test_runs_saved_before_these_figures_still_show(admin):
    """An older run (no per-notification records): its stored figures are shown unchanged, not recomputed."""
    from app.db import SessionLocal
    from app.models import SyncRun
    from app.services.tafe_sync import run_json
    old_step = {"considered": 7, "created": 0, "updated": 0, "unchanged": 0, "history": 7, "skipped_other": 0,
                "skipped": {"older_than_window": 7}, "window_days": 45,
                "message": "7 notifications skipped: 7 older than the 45-day complaint window."}
    prog = {"units": [{"kind": "complaints"}], "done": [0], "failed": {}, "results": {"0": old_step}, "seen": []}
    stats = {"listed": 7, "new_notifications": 7, "complaints_created": 0, "history_only": 7, "skipped_other": 0}
    with SessionLocal() as db:
        run = SyncRun(run_key="old-format-2029", trigger="manual", status="done", date_from=date(2029, 6, 1),
                      date_to=date(2029, 6, 1), plants="1000", progress=json.dumps(prog), stats=json.dumps(stats))
        db.add(run)
        db.commit()
        j = run_json(run)
    assert j["detailed"] is False and j["stats"] == stats
    assert j["steps"][0]["history"] == 7 and j["steps"][0]["window_days"] == 45
    detail = admin.get(f"/api/admin/sync/runs/{j['id']}", headers=H).json()
    assert detail["stats"] == stats and detail["detailed"] is False
