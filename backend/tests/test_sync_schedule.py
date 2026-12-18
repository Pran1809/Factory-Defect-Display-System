"""Auto Sync reads ONLY yesterday (India time); Manual Sync keeps any dates. Also: all four searches, paging,
duplicates, field locks, older records left alone, partial failures and retries, and the faster TAFE reading
(signed-in session kept between calls, TIPS II reports read without searching the list again)."""
import json
import os
from datetime import date, datetime, time as dtime, timedelta, timezone

import pytest

from . import fake_tafe
from .conftest import H

IST = timezone(timedelta(hours=5, minutes=30))


def dm(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def row(no, day, plant, part, defect, level="I", status=""):
    return {"no": no, "type": "A1" if level == "I" else "N7", "date": dm(day), "part": part, "desc": "PIPE ASSY",
            "qty": 2, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": status,
            "defects": [defect], "whys": ["why one"]}


@pytest.fixture(scope="module")
def tafe(admin):
    from app.config import get_settings
    server, url = fake_tafe.start()
    keys = ("TAFE_URL", "TAFE_USER", "TAFE_PASS", "TAFE_AUTO_AI", "TAFE_DEBUG_DIR", "TAFE_SYNC_WEEKDAY",
            "TAFE_SYNC_TIMES")
    old = {k: os.environ.get(k) for k in keys}
    # this module tests the DAILY Auto Sync (yesterday only, 07:00 and 13:00), which is still available with
    # TAFE_SYNC_WEEKDAY empty; the weekly default is tested in test_weekly_grouping.py
    os.environ.update({"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                       "TAFE_DEBUG_DIR": "", "TAFE_SYNC_WEEKDAY": "", "TAFE_SYNC_TIMES": "07:00,13:00"})
    get_settings.cache_clear()
    st = fake_tafe.STATE
    st.tips1, st.tips2, st.duplicate_first = [], [], False
    yield st
    for flag in ("stop_paging", "tips2_get_other", "duplicate_first", "resp_shifted"):
        setattr(st, flag, False)
    st.honour_rows, st.fail_search, st.delay = True, set(), 0.0
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()   # load the settings again NOW, from the restored test environment (a later module may
                     # remove SECRET_KEY for a moment; settings first loaded then would sign everyone out)


@pytest.fixture(autouse=True)
def _fake_switches_off_after_each_test():
    """The fake TAFE is shared by the whole module: switches one test turns on must not leak into the next."""
    yield
    st = fake_tafe.STATE
    for flag in ("stop_paging", "tips2_get_other", "duplicate_first", "resp_shifted", "tips1_empty", "repeat_first_page"):
        setattr(st, flag, False)
    st.honour_rows, st.fail_search, st.delay = True, set(), 0.0
    st.require_selection = st.require_table_state = st.report_by_keyid = True


def tick(day: date, hh: int, mm: int):
    """One Auto Sync tick at that India time."""
    from app.db import SessionLocal
    from app.services.tafe_sync import run_json, scheduled_tick
    with SessionLocal() as db:
        run = scheduled_tick(db, now=datetime.combine(day, dtime(hh, mm), IST))
        return run_json(run) if run else None


def complaint(admin, no):
    items = admin.get(f"/api/admin/complaints?q={no}", headers=H).json()["items"]
    return admin.get(f"/api/admin/complaints/{items[0]['id']}", headers=H).json() if items else None


def notification(no):
    from app.db import SessionLocal
    from app.models import TafeNotification
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no=no).one_or_none()
        return None if n is None else {"qty": n.qty, "updated_at": n.updated_at, "status": n.status}


# ---------------------------------------------------------------- yesterday, India time

@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 12, 15, 7, 30, tzinfo=IST), date(2026, 12, 14)),            # the example in the request
    (datetime(2026, 12, 15, 0, 5, tzinfo=IST), date(2026, 12, 14)),             # just after midnight
    (datetime(2026, 12, 15, 23, 59, tzinfo=IST), date(2026, 12, 14)),           # late in the day: still the 14th
    (datetime(2027, 1, 1, 7, 0, tzinfo=IST), date(2026, 12, 31)),               # year end
    (datetime(2027, 3, 1, 7, 0, tzinfo=IST), date(2027, 2, 28)),                # month end
    (datetime(2028, 3, 1, 7, 0, tzinfo=IST), date(2028, 2, 29)),                # leap year
    (datetime(2026, 5, 1, 13, 0, tzinfo=IST), date(2026, 4, 30)),               # 30-day month
    (datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc), date(2026, 12, 14)),   # 15/12 01:30 in India -> 14/12
    (datetime(2026, 12, 14, 18, 29, tzinfo=timezone.utc), date(2026, 12, 13)),  # 14/12 23:59 in India -> 13/12
    (datetime(2026, 12, 15, 7, 30), date(2026, 12, 14)),                        # no zone: India time
])
def test_yesterday_is_the_previous_calendar_day_in_india(now, expected):
    from app.services.tafe_sync import yesterday_ist
    assert yesterday_ist(now) == expected


# ---------------------------------------------------------------- Auto Sync: yesterday only

TODAY = date(2027, 1, 1)                 # Auto Sync runs on 1 January ...
YDAY = date(2026, 12, 31)                # ... and must read 31 December only (year end)
BEFORE = date(2026, 12, 30)


def test_auto_sync_reads_only_yesterday_in_all_four_searches(admin, tafe):
    tafe.tips1 = [row("7100000001", BEFORE, "1000", "OLD-1", "Old defect on 30/12")]
    # a manual sync of 30/12 first: an older complaint that the Auto Sync must not touch
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "date_from": BEFORE.isoformat(), "date_to": BEFORE.isoformat()},
                   headers=H).json()
    assert r["status"] == "done" and r["stats"]["complaints_created"] == 1
    old_c = complaint(admin, "7100000001")
    old_n = notification("7100000001")

    tafe.tips1 = [
        row("7100000001", BEFORE, "1000", "OLD-1", "Old defect CHANGED on TAFE"),    # older: TAFE changed it
        row("7100000002", BEFORE, "1030", "OLD-2", "Day before, never synced"),      # older: must not be imported
        row("7100000011", YDAY, "1000", "Y-1000-I", "Yesterday Madurai TIPS I"),
        row("7100000012", YDAY, "1000", "Y-1000-Ib", "Yesterday Madurai TIPS I second"),
        row("7100000021", YDAY, "1030", "Y-1030-I", "Yesterday Doddaballapur TIPS I"),
        row("7100000099", TODAY, "1030", "T-1", "Today: not yet"),                   # today: must not be imported
    ]
    tafe.tips1[0]["qty"] = 9
    tafe.tips2 = [
        row("7200000011", YDAY, "1000", "Y-1000-II", "Yesterday Madurai TIPS II", "II"),
        row("7200000021", YDAY, "1030", "Y-1030-II", "Yesterday Doddaballapur TIPS II", "II"),
        row("7200000022", YDAY, "1030", "Y-1030-IIb", "Yesterday Doddaballapur TIPS II second", "II"),
        row("7200000002", BEFORE, "1030", "OLD-3", "Day before TIPS II", "II"),
    ]
    tafe.duplicate_first = True   # TAFE lists the first TIPS I row twice: it must be stored once

    run = tick(TODAY, 7, 30)
    tafe.duplicate_first = False
    assert run["status"] == "done", run["log"]
    assert run["trigger"] == "schedule"
    assert run["date_from"] == run["date_to"] == YDAY.isoformat()
    assert any("Auto Sync: yesterday only, 31/12/2026" in line for line in run["log"])

    searches = {(s["kind"], s.get("level"), s["plant"]): s for s in run["steps"] if s["kind"] in ("tips", "resp")}
    assert set(searches) == {("tips", "I", "1000"), ("tips", "II", "1000"), ("tips", "I", "1030"),
                             ("tips", "II", "1030"), ("resp", None, "1000"), ("resp", None, "1030")}
    for s in searches.values():
        assert s["state"] == "done" and s["label"].endswith("31/12/2026")   # every search: yesterday only
    found = {k: searches[("tips",) + k]["found"] for k in (("I", "1000"), ("II", "1000"), ("I", "1030"), ("II", "1030"))}
    assert found == {("I", "1000"): 2, ("II", "1000"): 1, ("I", "1030"): 1, ("II", "1030"): 2}
    # the log names each search's date and count
    for label in ("TIPS I, Madurai K Patti 1000, 31/12/2026: 2 notification(s) found",
                  "TIPS II, Madurai K Patti 1000, 31/12/2026: 1 notification(s) found",
                  "TIPS I, Doddaballapur 1030, 31/12/2026: 1 notification(s) found",
                  "TIPS II, Doddaballapur 1030, 31/12/2026: 2 notification(s) found"):
        assert any(label in line for line in run["log"]), label

    yesterday = ["7100000011", "7100000012", "7100000021", "7200000011", "7200000021", "7200000022"]
    assert run["stats"]["complaints_created"] == len(yesterday)
    for no in yesterday:
        c = complaint(admin, no)
        assert c and c["status"] == "draft" and c["inspection_date"] == YDAY.isoformat()
    for no in ("7100000002", "7100000099", "7200000002"):
        assert complaint(admin, no) is None and notification(no) is None   # other days: not read at all

    # the older complaint and its notification are exactly as before
    assert complaint(admin, "7100000001") == old_c
    assert notification("7100000001") == old_n

    # no duplicates: the twice-listed row is one notification and one complaint
    lst = admin.get("/api/admin/complaints?q=7100000011", headers=H).json()
    assert lst["total"] == 1


def test_auto_sync_updates_changes_keeps_locks_and_records_conflicts(admin, tafe):
    c = complaint(admin, "7100000011")
    pid = c["parts"][0]["id"]
    key = f"part.description@{pid}"      # the lock of this defect (complaints from the sync are grouped)
    r = admin.put(f"/api/admin/parts/{pid}", json={"description": "Pipe end damaged (checked by QA)"}, headers=H)
    assert r.status_code == 200 and key in r.json()["tafe"]["locked"]
    n = next(x for x in tafe.tips1 if x["no"] == "7100000011")
    n["qty"], n["status"], n["defects"] = 5, "CLOSED", ["Yesterday Madurai TIPS I - text changed on TAFE"]
    before = admin.get("/api/admin/complaints?source=tafe&page_size=100", headers=H).json()["total"]

    run = tick(TODAY, 13, 30)   # the afternoon slot reads yesterday again
    assert run["status"] == "done" and run["date_from"] == run["date_to"] == YDAY.isoformat()
    assert run["stats"]["complaints_created"] == 0 and run["stats"]["complaints_updated"] == 1
    c = complaint(admin, "7100000011")
    assert c["parts"][0]["quantity_rejected"] == 5                                   # not locked: updated
    assert c["parts"][0]["description"] == "Pipe end damaged (checked by QA)"       # locked: kept
    assert c["tafe"]["conflicts"][key]["tafe"] == "Yesterday Madurai TIPS I - text changed on TAFE"
    assert admin.get("/api/admin/complaints?source=tafe&page_size=100", headers=H).json()["total"] == before

    # the same slot again: already done, nothing happens
    again = tick(TODAY, 13, 45)
    assert again["run_key"] == run["run_key"] and again["status"] == "done"


def test_a_failed_search_is_reported_not_zero_and_retried(admin, tafe, monkeypatch):
    from app.services import tafe_sync
    monkeypatch.setattr(tafe_sync, "RETRY_MINUTES", -1)   # no 10-minute wait in the test (the DB rounds seconds)
    day, yday = date(2027, 3, 1), date(2027, 2, 28)   # month end (not a leap year)
    tafe.tips1 = [row("7300000001", yday, "1000", "M-1", "Feb Madurai I"), row("7300000002", yday, "1030", "M-2", "Feb Dodd I")]
    tafe.tips2 = [row("7400000001", yday, "1000", "M-3", "Feb Madurai II", "II"),
                  row("7400000002", yday, "1030", "M-4", "Feb Dodd II", "II")]
    tafe.fail_search = {("II", "1030")}   # TAFE answers this one search with a server error

    run = tick(day, 7, 30)
    assert run["status"] == "incomplete", run["log"]
    bad = [s for s in run["steps"] if s["state"] == "failed"]
    assert [s["label"] for s in bad] == ["TIPS II, Doddaballapur 1030, 28/02/2027"]
    assert "found" not in bad[0] and "500" in bad[0]["error"]           # a failure, never "0 found"
    assert any("FAILED" in line and "TIPS II, Doddaballapur 1030" in line for line in run["log"])
    assert run["problems"] and "2 of" not in run["error"] and "1 of 6" in run["error"]
    for no in ("7300000001", "7300000002", "7400000001"):               # the other searches were processed
        assert complaint(admin, no)
    assert complaint(admin, "7400000002") is None

    tafe.fail_search = set()                                            # TAFE works again: the slot retries
    run = tick(day, 7, 45)
    assert run["status"] == "done" and run["tries"] == 2, run["log"]
    assert run["stats"]["complaints_created"] == 4                       # 3 earlier + the retried one, no duplicates
    assert complaint(admin, "7400000002")["parts"][0]["description"] == "Feb Dodd II"
    assert admin.get("/api/admin/complaints?q=74000000", headers=H).json()["total"] == 2


def test_failed_search_retry_from_the_sync_page(admin, tafe):
    yday = date(2027, 4, 9)
    tafe.tips1 = [row("7500000001", yday, "1000", "R-1", "Retry me")]
    tafe.tips2 = []
    tafe.fail_search = {("I", "1000")}
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "date_from": yday.isoformat(), "date_to": yday.isoformat()}, headers=H).json()
    assert run["status"] == "incomplete" and complaint(admin, "7500000001") is None
    tafe.fail_search = set()
    run = admin.post(f"/api/admin/sync/runs/{run['id']}/continue", headers=H).json()
    assert run["status"] == "done" and run["tries"] == 2 and complaint(admin, "7500000001")


# ---------------------------------------------------------------- Manual Sync keeps any dates

def test_manual_sync_keeps_custom_and_historical_dates(admin, tafe):
    tafe.tips1 = [row("7600000001", date(2026, 10, 5), "1000", "H-1", "History row"),
                  row("7600000002", date(2026, 11, 20), "1030", "H-2", "History row 2")]
    tafe.tips2 = []
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "date_from": "2026-10-01", "date_to": "2026-11-30"}, headers=H).json()
    assert r["status"] == "done"
    assert (r["date_from"], r["date_to"]) == ("2026-10-01", "2026-11-30")          # not narrowed to yesterday
    tips = [s for s in r["steps"] if s["kind"] == "tips"]
    assert len(tips) == 8                                                          # 2 windows x 2 plants x I/II
    assert {s["label"].split(", ")[-1] for s in tips} == {"01/10/2026 to 31/10/2026", "01/11/2026 to 30/11/2026"}
    assert r["stats"]["listed"] == 2 and notification("7600000001") and notification("7600000002")
    # "days" still works and looks back that many days from today
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 3}, headers=H).json()
    assert r["status"] == "done"
    assert date.fromisoformat(r["date_to"]) - date.fromisoformat(r["date_from"]) == timedelta(days=2)


# ---------------------------------------------------------------- paging and TIPS II reports

def test_every_page_is_read_even_when_tafe_ignores_the_page_size(admin, tafe):
    yday = date(2027, 6, 14)
    tafe.tips1 = [row(f"77000000{i:02d}", yday, "1000", f"PG-{i}", f"Paging row {i}") for i in range(23)]
    tafe.tips2 = []
    tafe.honour_rows = False   # TAFE answers pages of 10 whatever is asked
    run = tick(date(2027, 6, 15), 7, 30)
    tafe.honour_rows = True
    assert run["status"] == "done"
    s = next(x for x in run["steps"] if x["kind"] == "tips" and x["level"] == "I" and x["plant"] == "1000")
    assert s["found"] == 23 and s["details_read"] == 23 and run["stats"]["complaints_created"] == 23


def test_paging_that_stops_early_is_a_failure_not_missing_rows(admin, tafe):
    yday = date(2027, 7, 1)
    tafe.tips1 = [row(f"78000000{i:02d}", yday, "1030", f"SP-{i}", f"Short page {i}") for i in range(14)]
    tafe.stop_paging = True
    run = tick(date(2027, 7, 2), 7, 30)
    tafe.stop_paging = False
    assert run["status"] == "incomplete"
    s = next(x for x in run["steps"] if x["kind"] == "tips" and x["level"] == "I" and x["plant"] == "1030")
    assert s["state"] == "failed" and "only 10 could be read" in s["error"]
    assert run["stats"]["complaints_created"] == 0   # nothing half-read was turned into complaints


def test_tips2_reports_are_each_opened_from_the_list_and_checked(admin, tafe):
    """Live on 16/12/2026 TAFE's report address ignored another row's keyid (it showed 4000020702 for 4000020703),
    so every TIPS II report is opened through the list, like TAFE's own page does."""
    yday = date(2027, 8, 4)
    tafe.tips1 = []
    tafe.tips2 = [row(f"79000000{i:02d}", yday, "1030", f"T2-{i}", f"TIPS II defect {i}", "II") for i in range(5)]
    pressed = len(tafe.pressed)
    run = tick(date(2027, 8, 5), 7, 30)
    assert run["status"] == "done" and run["stats"]["details_read"] == 5
    assert sum(p.endswith(":hiddenCommand") for p in tafe.pressed[pressed:]) == 5     # one per row
    for i in range(5):
        assert complaint(admin, f"79000000{i:02d}")["parts"][0]["description"] == f"TIPS II defect {i}"

    # even if the report address would answer with another notification, it is never used
    yday = date(2027, 8, 11)
    tafe.tips2 = [row(f"79100000{i:02d}", yday, "1000", f"W2-{i}", f"Wrong-page test {i}", "II") for i in range(3)]
    tafe.tips2_get_other = True
    pressed = len(tafe.pressed)
    run = tick(date(2027, 8, 12), 7, 30)
    tafe.tips2_get_other = False
    assert run["status"] == "done" and run["stats"]["details_read"] == 3
    assert sum(p.endswith(":hiddenCommand") for p in tafe.pressed[pressed:]) == 3
    for i in range(3):
        assert complaint(admin, f"79100000{i:02d}")["parts"][0]["description"] == f"Wrong-page test {i}"


# ---------------------------------------------------------------- the signed-in session is kept between calls

def test_unfinished_run_continues_with_the_same_tafe_session(admin, tafe):
    from app.db import SessionLocal
    from app.services.tafe_sync import execute, start_manual
    yday = date(2027, 9, 1)
    tafe.tips1 = [row("7900000101", yday, "1000", "S-1", "Session test")]
    tafe.tips2 = []
    tafe.delay = 0.7   # the first search takes a few seconds, so the 26-second budget ends after it
    try:
        with SessionLocal() as db:
            run = start_manual(db, yday, yday, None)
            first = execute(db, run.id, budget=26)
            assert first.status == "partial"
            logins = tafe.logins
            second = execute(db, run.id, budget=None)
            assert second.status == "done"
            assert tafe.logins == logins                       # no second sign-in
            assert "continuing with the TAFE session" in second.log
    finally:
        tafe.delay = 0.0


# ---------------------------------------------------------------- Sync now needs an explicit confirmation

def _run_count():
    from sqlalchemy import func, select
    from app.db import SessionLocal
    from app.models import SyncRun
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(SyncRun))


def test_sync_now_never_starts_without_confirmation(admin, tafe):
    """The page first asks the server for the dates (nothing starts); only the dialog's Start sends confirmed."""
    before, hits = _run_count(), fake_tafe.STATE.hits
    r = admin.post("/api/admin/sync/start", json={"days": 3}, headers=H)
    assert r.status_code == 428 and r.json()["code"] == "confirm_required"
    plan = r.json()["plan"]
    assert plan["days"] == 3 and plan["large"] is False and plan["plants"] == ["1000", "1030"]
    assert date.fromisoformat(plan["date_to"]) - date.fromisoformat(plan["date_from"]) == timedelta(days=2)
    r = admin.post("/api/admin/sync/start", json={}, headers=H)            # the page's default (no days typed)
    assert r.status_code == 428 and r.json()["plan"]["days"] == 3 and r.json()["plan"]["large"] is False
    assert _run_count() == before and fake_tafe.STATE.hits == hits        # no run created, TAFE not contacted
    # the dialog's own address only describes the sync
    r = admin.post("/api/admin/sync/plan", json={"date_from": "2026-12-14", "date_to": "2026-12-14"}, headers=H)
    assert r.status_code == 200 and r.json()["days"] == 1 and r.json()["large"] is False
    assert _run_count() == before and fake_tafe.STATE.hits == hits


def test_a_long_range_needs_a_second_confirmation(admin, tafe):
    before = _run_count()
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "days": 100}, headers=H)
    assert r.status_code == 428 and r.json()["code"] == "confirm_large_required"
    assert r.json()["plan"]["days"] == 100 and r.json()["plan"]["large"] is True
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": "2026-12-14", "date_to": "2026-12-14"},
                   headers=H)
    assert r.status_code == 200, r.text                                   # one day: the normal confirmation is enough
    assert _run_count() == before + 1


# ---------------------------------------------------------------- details pages as the live portal answers them

def _stored(no):
    from types import SimpleNamespace
    from app.db import SessionLocal
    from app.models import TafeNotification
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no=no).one()
        return SimpleNamespace(details_error=n.details_error, defect_texts=n.defect_texts or "",
                               details_fetched_at=n.details_fetched_at, priority_type=n.priority_type,
                               resp_days=n.resp_days)


def test_tips2_details_send_the_row_selection_like_tafes_own_page(admin, tafe):
    """The fake portal (like the live one) opens a TIPS II record only when the row selection is sent with
    View Details, and here it also refuses reports by keyid alone: every row is opened the list way."""
    yday = date(2027, 7, 14)
    tafe.tips1 = []
    tafe.tips2 = [row(f"88000000{i}", yday, "1030", f"S-{i}", f"Selection defect {i}", level="II") for i in range(3)]
    tafe.report_by_keyid = False
    try:
        run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": yday.isoformat(),
                                                        "date_to": yday.isoformat()}, headers=H).json()
    finally:
        tafe.report_by_keyid = True
    assert run["status"] == "done", run.get("error")
    for i in range(3):
        n = _stored(f"88000000{i}")
        assert n.details_error is None and f"Selection defect {i}" in n.defect_texts


def test_an_empty_tips1_details_page_is_reported_and_not_stored_as_a_record(admin, tafe):
    yday = date(2027, 7, 20)
    tafe.tips1 = [row("8900000001", yday, "1000", "E-1", "never shown")]
    tafe.tips2 = []
    tafe.tips1_empty = True
    try:
        run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": yday.isoformat(),
                                                        "date_to": yday.isoformat()}, headers=H).json()
    finally:
        tafe.tips1_empty = False
    step = next(s for s in run["steps"] if s["kind"] == "tips" and s["level"] == "I" and s["plant"] == "1000")
    assert step["details_failed"] == 1 and step["details_read"] == 0
    n = _stored("8900000001")
    assert "empty TIPS I details page" in (n.details_error or "") and n.details_fetched_at is None
    assert any("empty TIPS I details page" in line for line in run["log"])
    assert complaint(admin, "8900000001") is None           # no incomplete complaint without TAFE details
    assert run["status"] == "incomplete" and step["state"] == "failed" and "1 of 1 details" in (run["error"] or "")


def test_tips1_view_details_sends_the_same_fields_as_the_browser(admin, tafe):
    """Regression for the empty TIPS I popups (15/12/2026): TAFE handles 'View Details' only when the click also
    sends the table state "<table>__update" naming the clicked row. Compared with a real browser click (evidence in
    fixtures/tafe_real/tips1_view_details_request.json), including a row on a later page of the result."""
    import json
    import re as _re
    evidence = json.loads((fake_tafe.REAL / "tips1_view_details_request.json").read_text(encoding="utf-8"))
    yday = date(2027, 8, 3)
    tafe.tips1 = [row(f"91000000{i:02d}", yday, "1000", f"T-{i}", f"Table state defect {i}") for i in range(12)]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": yday.isoformat(),
                                                    "date_to": yday.isoformat()}, headers=H).json()
    assert run["status"] == "done", run.get("error")
    for i in range(12):   # every popup was handled (the fake answers an EMPTY popup without the table state)
        assert f"Table state defect {i}" in _stored(f"91000000{i:02d}").defect_texts
    # the last request (a row on the 2nd page) has every field the browser sent, and names its own row
    sent = {_re.sub(r"^jsfwmp\d+", "P", k) for k in tafe.last_details_fields}
    # the fields the CLICK adds (the page's own form inputs come from TAFE's HTML, which the fake keeps simpler)
    click_fields = [*evidence["structural_values"], "__forms", "keyid", "notificationNo"]
    missing = [k for k in click_fields if k not in sent]
    assert not missing, missing
    f = {_re.sub(r"^jsfwmp\d+", "P", k): v for k, v in tafe.last_details_fields.items()}
    local = f["P:javax.faces.source"].rsplit(":", 2)[-2]
    assert local in f["P:searchResultsForm:asyncTable__update"].split(",")
    assert f["P:searchResultsForm:asyncTable__first"] == "10"          # the page that row was shown on


def test_without_the_table_state_tafe_gives_an_empty_popup(admin, tafe, monkeypatch):
    """The old request (no table state) reproduces the live failure: an empty popup, reported as a failed read."""
    from app.services.tafe import reader
    monkeypatch.setattr(reader.TipsList, "_table_state", lambda self, row: {})
    yday = date(2027, 8, 4)
    tafe.tips1 = [row("9200000001", yday, "1000", "U-1", "never shown")]
    tafe.tips2 = []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": yday.isoformat(),
                                                    "date_to": yday.isoformat()}, headers=H).json()
    step = next(s for s in run["steps"] if s["kind"] == "tips" and s["level"] == "I" and s["plant"] == "1000")
    assert step["details_failed"] == 1 and "empty TIPS I details page" in (_stored("9200000001").details_error or "")


def test_details_naming_another_notification_fail_and_make_no_complaint(admin, tafe):
    yday = date(2027, 8, 5)
    bad = row("9300000001", yday, "1000", "W-1", "should not be stored")
    bad["shown_no"] = "9399999999"                                   # TAFE's popup is about another notification
    tafe.tips1, tafe.tips2 = [bad], []
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": yday.isoformat(),
                                                    "date_to": yday.isoformat()}, headers=H).json()
    step = next(s for s in run["steps"] if s["kind"] == "tips" and s["level"] == "I" and s["plant"] == "1000")
    assert step["state"] == "failed" and step["details_unreadable"] == 1 and run["status"] == "incomplete"
    n = _stored("9300000001")
    assert "is for notification 9399999999, not 9300000001" in n.details_error and "should not" not in n.defect_texts
    assert complaint(admin, "9300000001") is None


def _resp_run(admin, day):
    return admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": day.isoformat(),
                                                     "date_to": day.isoformat()}, headers=H).json()


def test_response_times_attach_to_the_right_notifications(admin, tafe):
    day = date(2027, 8, 6)
    tafe.tips1, tafe.tips2 = [row("9400000001", day, "1000", "R-1", "crack")], [row("9400000002", day, "1030", "R-2", "leak", "II")]
    run = _resp_run(admin, day)
    resp = {s["plant"]: s for s in run["steps"] if s["kind"] == "resp"}
    assert (resp["1000"]["found"], resp["1000"]["matched"], resp["1000"]["updated"]) == (1, 1, 1)
    assert (resp["1030"]["found"], resp["1030"]["matched"], resp["1030"]["updated"]) == (1, 1, 1)
    one, two = _stored("9400000001"), _stored("9400000002")
    assert one.priority_type == "TIPS Methodologies I" and json.loads(one.resp_days)["days_containment"] == "2"
    assert two.priority_type == "TIPS Methodologies II" and json.loads(two.resp_days)["days_capa"] == "-"   # TAFE's own "-"


def test_response_time_for_another_plant_or_date_is_never_attached(admin, tafe):
    day = date(2027, 8, 7)
    other = row("9400000003", day, "1000", "R-3", "crack")
    other["resp_date"] = "01/01/2027"                  # same number, but the response page names another date
    tafe.tips1, tafe.tips2 = [other], []
    run = _resp_run(admin, day)
    resp = next(s for s in run["steps"] if s["kind"] == "resp" and s["plant"] == "1000")
    # a row outside the searched dates means TAFE ignored the filter: the whole search fails, nothing attached
    assert resp["state"] == "failed" and "outside the searched dates" in resp["error"]
    n = _stored("9400000003")
    assert n.priority_type is None and n.resp_days is None


def test_a_shifted_response_time_page_fails_and_stores_nothing(admin, tafe):
    day = date(2027, 8, 9)
    tafe.tips1, tafe.tips2 = [row("9400000004", day, "1000", "R-4", "crack")], []
    tafe.resp_shifted = True                            # the number column shows the date, as the old reading did
    run = _resp_run(admin, day)
    resp = next(s for s in run["steps"] if s["kind"] == "resp" and s["plant"] == "1000")
    assert resp["state"] == "failed" and "where the notification number should be" in resp["error"]
    assert run["status"] != "done" and _stored("9400000004").resp_days is None


def test_response_times_over_more_than_one_page(admin, tafe):
    """Run 8 on 16/12/2026 crashed here: 12 response-time rows = 2 pages of TAFE's table."""
    day = date(2027, 10, 4)
    tafe.tips1 = [row(f"94100000{i:02d}", day, "1000", f"P-{i}", "crack") for i in range(12)]
    tafe.tips2 = []
    run = _resp_run(admin, day)
    resp = next(s for s in run["steps"] if s["kind"] == "resp" and s["plant"] == "1000")
    assert run["status"] == "done", run.get("error")
    assert (resp["found"], resp["matched"], resp["updated"]) == (12, 12, 12)
    assert json.loads(_stored("9410000011").resp_days)["days_containment"] == "2"   # a row from page 2


def test_paging_fields_are_not_left_on_the_form_for_the_next_search(tafe):
    """After reading page 2, the next search on the same TAFE form must start at row 1 again."""
    from app.services.tafe.client import TafeClient
    from app.services.tafe.reader import read_response_times
    day = date(2027, 10, 5)
    tafe.tips1 = [row(f"94200000{i:02d}", day, "1000", f"P-{i}", "crack") for i in range(12)]
    cache = {}
    c = TafeClient(note=lambda m: None)
    try:
        c.login()
        assert len(read_response_times(c, day, day, "1000", cache=cache)) == 12
        # the paging position is not left on the form: the form asks for row 1 again (TAFE remembers positions)
        assert {k.rsplit(":", 1)[-1]: v for k, v in cache["resp_form"].fields.items()
                if k.endswith(("asyncTable__first", "asyncTable__rows"))} in ({}, {"asyncTable__first": "0", "asyncTable__rows": "10"})
        assert len(read_response_times(c, day, day, "1000", cache=cache)) == 12    # the same search again: all rows
    finally:
        c.close()


def test_a_page_that_repeats_rows_fails_the_search(admin, tafe):
    """If TAFE answers 'next page' with rows already read, the search fails: rows are never silently missing."""
    day = date(2027, 10, 6)
    tafe.tips1 = [row(f"94300000{i:02d}", day, "1000", f"P-{i}", "crack") for i in range(12)]
    tafe.tips2 = []
    tafe.repeat_first_page = True
    run = _resp_run(admin, day)
    tips = next(s for s in run["steps"] if s["kind"] == "tips" and s["level"] == "I" and s["plant"] == "1000")
    assert tips["state"] == "failed" and "already read" in tips["error"] and run["status"] != "done"


def test_response_times_where_rows_on_two_pages_share_a_part_description(admin, tafe):
    """Live on 16/12/2026 (Madurai K Patti 1000, 07/10-20/10/2026): 18 rows, 15 part descriptions. TAFE names each
    response-time row after its part description, so page 2 had row ids already seen on page 1. TAFE HAD moved
    to page 2, and the search must read all 18 rows."""
    day = date(2027, 10, 7)
    descs = [f"ASSY PIPE {i}" for i in range(15)] + ["ASSY PIPE 1", "ASSY PIPE 2", "ASSY PIPE 3"]   # 3 on page 2 repeat
    tafe.tips1 = [{**row(f"94400000{i:02d}", day, "1000", f"P-{i}", "crack"), "desc": d} for i, d in enumerate(descs)]
    tafe.tips2 = []
    run = _resp_run(admin, day)
    resp = next(s for s in run["steps"] if s["kind"] == "resp" and s["plant"] == "1000")
    assert run["status"] == "done", run.get("error")
    assert (resp["found"], resp["matched"], resp["updated"]) == (18, 18, 18)
    assert json.loads(_stored("9440000017").resp_days)["days_containment"] == "2"   # the last row, on page 2


def test_a_response_time_page_that_did_not_change_still_fails(admin, tafe):
    """The check is not weakened: if TAFE answers 'next page' with page 1 again, the search fails."""
    day = date(2027, 10, 8)
    tafe.tips1 = [{**row(f"94500000{i:02d}", day, "1000", f"P-{i}", "crack"), "desc": f"ASSY PIPE {i}"} for i in range(12)]
    tafe.tips2 = []
    tafe.repeat_first_page = True
    run = _resp_run(admin, day)
    resp = next(s for s in run["steps"] if s["kind"] == "resp" and s["plant"] == "1000")
    assert resp["state"] == "failed" and "already read" in resp["error"] and run["status"] != "done"
    tips = next(s for s in run["steps"] if s["kind"] == "tips" and s["level"] == "I" and s["plant"] == "1000")
    assert tips["state"] == "failed"                  # the TIPS I list repeats page 1 too, and also fails
