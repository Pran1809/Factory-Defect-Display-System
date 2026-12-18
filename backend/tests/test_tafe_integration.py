"""The whole TAFE reading, end to end against the fake portal (which behaves like the live one where that was
observed): all three tables over many pages, both plants, row checks, details that are empty / about another
record / need a new sign-in, retries that read only what failed, no duplicates, and interrupted runs.

Each test uses its own dates (2028) so no other test's rows are in its searches."""
import json
import os
from datetime import date, timedelta

import pytest

from . import fake_tafe
from .conftest import H

FLAGS = ("stop_paging", "tips2_get_other", "duplicate_first", "resp_shifted", "tips1_empty", "repeat_first_page",
         "ignore_plant")


def dm(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def row(no, day, plant, part, defect, level="I", desc="PIPE ASSY"):
    return {"no": no, "type": "A1" if level == "I" else "N7", "date": dm(day), "part": part, "desc": desc,
            "qty": 2, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "",
            "defects": [defect], "whys": ["why one"]}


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
    st.tips1, st.tips2 = [], []
    yield st
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()


@pytest.fixture(autouse=True)
def _clean_fake(tafe):
    """Every switch is off and the lists are empty before and after each test (no test leaks into the next)."""
    def reset():
        st = fake_tafe.STATE
        for flag in FLAGS:
            setattr(st, flag, False)
        st.tips1, st.tips2 = [], []
        st.honour_rows, st.fail_search, st.delay, st.page_size = True, set(), 0.0, 10
        st.require_selection = st.require_table_state = st.report_by_keyid = st.keyid_shows_selected = True
        for s in ("tips2_empty_once", "tips1_empty_once", "tips1_other_once", "expire_on_details"):
            getattr(st, s).clear()
    reset()
    yield
    reset()


def sync(admin, day_from, day_to=None):
    day_to = day_to or day_from
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                  "date_from": day_from.isoformat(), "date_to": day_to.isoformat()},
                   headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def step(run, kind, plant, level=None):
    return next(s for s in run["steps"] if s["kind"] == kind and s["plant"] == plant
                and (level is None or s.get("level") == level))


def stored(no):
    from app.db import SessionLocal
    from app.models import TafeNotification
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no=no).one_or_none()
        return None if n is None else {"error": n.details_error, "defects": json.loads(n.defect_texts or "[]"),
                                       "resp": json.loads(n.resp_days or "null"), "complaint_id": n.complaint_id,
                                       "plant": n.plant, "fetched": n.details_fetched_at}


def count(model, **kw):
    from app.db import SessionLocal
    from app import models
    with SessionLocal() as db:
        return db.query(getattr(models, model)).filter_by(**kw).count()


def counted(no):
    """How many complaints the notification is counted in (always 1 once it has one: never a duplicate)."""
    from app.db import SessionLocal
    from app.models import Complaint, TafeNotification
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no=no).one_or_none()
        if n is None or n.complaint_id is None:
            return 0
        return db.query(Complaint).filter_by(id=n.complaint_id).count()


def presses(tafe, since, ending):
    return sum(p.endswith(ending) for p in tafe.pressed[since:])


# ---------------------------------------------------------------- many pages, all three tables

def test_tips1_more_than_100_rows_on_both_plants(admin, tafe):
    day = date(2028, 1, 4)
    tafe.tips1 = ([row(f"81000{i:05d}", day, "1000", f"A-{i}", f"TIPS I defect {i}") for i in range(130)]
                  + [row(f"81100{i:05d}", day, "1030", f"B-{i}", f"DBR defect {i}") for i in range(12)])
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert step(run, "tips", "1000", "I")["found"] == 130 and step(run, "tips", "1030", "I")["found"] == 12
    assert step(run, "tips", "1000", "I")["details_read"] == 130
    assert stored("8100000129")["defects"] == ["TIPS I defect 129"]          # the last row of the last page
    assert stored("8110000011")["plant"] == "1030"
    resp = step(run, "resp", "1000")
    assert resp["found"] == 130 and resp["matched"] == 130                   # 130 response-time rows, 3 pages


def test_tips2_over_several_pages_with_shared_part_numbers(admin, tafe):
    """25 TIPS II rows (3 pages), every two sharing a part number - the 16/12/2026 case (4000020702 / 0703)."""
    day = date(2028, 1, 6)
    tafe.tips2 = [row(f"82000{i:05d}", day, "1000", f"SAME-{i // 2}", f"TIPS II defect {i}", "II") for i in range(25)]
    before = len(tafe.pressed)
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert step(run, "tips", "1000", "II")["details_read"] == 25
    for i in range(25):
        assert stored(f"82000{i:05d}")["defects"] == [f"TIPS II defect {i}"]
    assert presses(tafe, before, ":hiddenCommand") == 25                     # every report opened from the list


def test_the_live_tips2_case_4000020703_is_read_correctly(admin, tafe):
    """Exactly what failed live: three TIPS II rows of plant 1000, two for the same part. TAFE's report address
    shows the PREVIOUSLY selected report for another keyid; the reader never relies on it."""
    day = date(2028, 1, 8)
    tafe.tips2 = [row("4800020702", day, "1000", "2330A3180169", "Deflector deep scratches", "II"),
                  row("4800020703", day, "1000", "2330A3180169", "Deflector dent", "II"),
                  row("4800020709", day, "1000", "3327A00601", "Pipe bend issue", "II")]
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert stored("4800020703")["defects"] == ["Deflector dent"] and stored("4800020703")["error"] is None


def test_response_times_more_than_100_rows_with_repeated_row_ids(admin, tafe):
    day = date(2028, 1, 10)
    # the response-time table names rows after the part description: 8 descriptions for 115 rows
    tafe.tips1 = [row(f"83000{i:05d}", day, "1030", f"R-{i}", "crack", desc=f"ASSY PIPE {i % 8}") for i in range(115)]
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    resp = step(run, "resp", "1030")
    assert (resp["found"], resp["matched"]) == (115, 115)
    assert stored("8300000114")["resp"]["days_containment"] == "2"


def test_pages_of_ten_when_tafe_ignores_the_requested_page_size(admin, tafe):
    day = date(2028, 1, 12)
    tafe.honour_rows = False
    tafe.tips1 = [row(f"84000{i:05d}", day, "1000", f"P-{i}", f"defect {i}", desc=f"D{i % 3}") for i in range(37)]
    tafe.tips2 = [row(f"84100{i:05d}", day, "1000", f"Q-{i}", f"defect {i}", "II") for i in range(23)]
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert step(run, "tips", "1000", "I")["found"] == 37 and step(run, "tips", "1000", "II")["found"] == 23
    assert step(run, "resp", "1000")["found"] == 60       # the response-time table lists TIPS I and TIPS II rows


@pytest.mark.parametrize("level", ["I", "II"])
def test_a_genuinely_repeated_page_fails_the_search(admin, tafe, level):
    day = date(2028, 1, 14) + timedelta(days=0 if level == "I" else 1)
    rows = [row(f"85{level == 'I' and 0 or 1}00{i:05d}", day, "1000", f"P-{i}", "x", level) for i in range(15)]
    setattr(tafe, "tips1" if level == "I" else "tips2", rows)
    tafe.repeat_first_page = True
    run = sync(admin, day)
    s = step(run, "tips", "1000", level)
    assert s["state"] == "failed" and "already read" in s["error"] and run["status"] == "incomplete"
    assert stored(rows[-1]["no"]) is None                     # nothing of a broken search is stored


def test_paging_that_stops_early_fails_and_stores_nothing(admin, tafe):
    day = date(2028, 1, 17)
    tafe.tips2 = [row(f"86000{i:05d}", day, "1030", f"P-{i}", "x", "II") for i in range(14)]
    tafe.stop_paging = True
    run = sync(admin, day)
    s = step(run, "tips", "1030", "II")
    assert s["state"] == "failed" and "only 10 could be read" in s["error"]
    assert stored("8600000000") is None


def test_one_notification_on_two_rows_is_stored_once(admin, tafe):
    day = date(2028, 1, 18)
    tafe.tips1 = [row(f"86100{i:05d}", day, "1000", f"P-{i}", f"d{i}") for i in range(3)]
    tafe.duplicate_first = True
    run = sync(admin, day)
    s = step(run, "tips", "1000", "I")
    assert run["status"] == "done" and s["found"] == 3 and s["duplicates"] == 1
    assert count("TafeNotification", notification_no="8610000000") == 1


# ---------------------------------------------------------------- the rows of a search are checked

def test_rows_of_another_plant_fail_the_search(admin, tafe):
    day = date(2028, 1, 20)
    tafe.tips1 = [row("8700000001", day, "1000", "P-1", "x"), row("8700000002", day, "1030", "P-2", "y")]
    tafe.ignore_plant = True                                      # TAFE ignores the plant filter
    run = sync(admin, day)
    s = step(run, "tips", "1000", "I")
    assert s["state"] == "failed" and "listed for plant 1030, but plant 1000 was searched" in s["error"]
    assert run["status"] == "incomplete"


def test_a_row_without_a_notification_number_fails_the_search(admin, tafe):
    day = date(2028, 1, 21)
    tafe.tips2 = [row("8710000001", day, "1030", "P-1", "x", "II"), {**row("", day, "1030", "P-2", "y", "II")}]
    run = sync(admin, day)
    s = step(run, "tips", "1030", "II")
    assert s["state"] == "failed" and "no notification number" in s["error"]
    assert stored("8710000001") is None


def test_different_date_ranges_read_only_their_own_dates(admin, tafe):
    a, b = date(2028, 1, 23), date(2028, 1, 25)
    tafe.tips1 = [row("8720000001", a, "1000", "P-1", "x"), row("8720000002", b, "1030", "P-2", "y"),
                  row("8720000003", b + timedelta(days=1), "1000", "P-3", "z")]
    run = sync(admin, a, b)
    assert run["status"] == "done", run.get("error")
    assert step(run, "tips", "1000", "I")["found"] == 1 and step(run, "tips", "1030", "I")["found"] == 1
    assert stored("8720000003") is None                           # the day after the range is not read


# ---------------------------------------------------------------- details

def test_an_empty_details_page_is_read_once_more_and_then_stored(admin, tafe):
    day = date(2028, 2, 1)
    tafe.tips1 = [row("8800000001", day, "1000", "E-1", "TIPS I text")]
    tafe.tips2 = [row("8800000002", day, "1000", "E-2", "TIPS II text", "II")]
    tafe.tips1_empty_once, tafe.tips2_empty_once = {"8800000001"}, {"8800000002"}
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert step(run, "tips", "1000", "I")["details_retried"] == 1
    assert step(run, "tips", "1000", "II")["details_retried"] == 1
    assert stored("8800000001")["defects"] == ["TIPS I text"] and stored("8800000002")["defects"] == ["TIPS II text"]


def test_a_tips1_popup_of_another_notification_is_read_again(admin, tafe):
    day = date(2028, 2, 3)
    tafe.tips1 = [row("8810000001", day, "1000", "W-1", "first"), row("8810000002", day, "1000", "W-2", "second")]
    tafe.tips1_other_once = {"8810000002"}
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert stored("8810000002")["defects"] == ["second"]          # never the other notification's text


def test_details_that_stay_wrong_fail_with_the_reason_and_make_no_complaint(admin, tafe):
    day = date(2028, 2, 5)
    bad = row("8820000002", day, "1000", "W-2", "never stored", "II")
    bad["shown_no"] = "8820000001"                                # the report keeps naming another notification
    other_plant = row("8820000003", day, "1000", "W-3", "never stored", "II")
    other_plant["shown_plant"] = "1030 - Doddaballapur"
    tafe.tips2 = [row("8820000001", day, "1000", "W-1", "fine", "II"), bad, other_plant]
    run = sync(admin, day)
    assert run["status"] == "incomplete"
    assert "is for notification 8820000001, not 8820000002" in stored("8820000002")["error"]
    assert "tried 2 times" in stored("8820000002")["error"]
    assert "plant 1030, not 1000" in stored("8820000003")["error"]
    assert stored("8820000002")["complaint_id"] is None and stored("8820000003")["complaint_id"] is None
    assert stored("8820000001")["defects"] == ["fine"] and stored("8820000001")["complaint_id"]


def test_session_expiry_during_details_signs_in_again_without_duplicates(admin, tafe):
    day = date(2028, 2, 7)
    tafe.tips1 = [row(f"883000000{i}", day, "1000", f"S-{i}", f"s1 {i}") for i in range(3)]
    tafe.tips2 = [row(f"883100000{i}", day, "1000", f"T-{i}", f"s2 {i}", "II") for i in range(3)]
    tafe.expire_on_details = {"8830000001", "8831000002"}
    logins = tafe.logins
    run = sync(admin, day)
    assert run["status"] == "done", run.get("error")
    assert tafe.logins - logins >= 3                              # first sign-in + once after each expiry
    assert run["stats"]["listed"] == 6                            # a search done again is not counted twice
    for i in range(3):
        assert stored(f"883000000{i}")["defects"] == [f"s1 {i}"] and stored(f"883100000{i}")["defects"] == [f"s2 {i}"]
        assert count("TafeNotification", notification_no=f"883000000{i}") == 1


# ---------------------------------------------------------------- recovery

def test_retry_reads_only_the_failed_details_and_keeps_the_rest(admin, tafe):
    day = date(2028, 2, 9)
    bad = row("8840000002", day, "1000", "R-2", "read on retry", "II")
    bad["shown_no"] = "8840000001"
    tafe.tips1 = [row("8840000009", day, "1000", "R-9", "tips one ok")]
    tafe.tips2 = [row("8840000001", day, "1000", "R-1", "ok", "II"), bad, row("8840000003", day, "1000", "R-3", "ok 3", "II")]
    run = sync(admin, day)
    assert run["status"] == "incomplete" and len(run["problems"]) == 1
    first_read = stored("8840000001")["fetched"]

    del bad["shown_no"]                                           # TAFE answers correctly now
    before = len(tafe.pressed)
    run = admin.post(f"/api/admin/sync/runs/{run['id']}/continue", headers=H).json()
    assert run["status"] == "done", run.get("error")
    assert presses(tafe, before, ":hiddenCommand") == 1           # only the failed notification's report
    assert presses(tafe, before, ":link") == 0                    # the TIPS I search that worked is not read again
    assert stored("8840000002")["defects"] == ["read on retry"] and stored("8840000002")["complaint_id"]
    assert stored("8840000001")["fetched"] == first_read           # earlier results kept, not read again
    assert counted("8840000002") == 1


def test_the_same_range_synced_twice_adds_nothing(admin, tafe):
    day = date(2028, 2, 11)
    tafe.tips1 = [row(f"88500000{i}", day, "1000", f"D-{i}", f"d {i}") for i in range(4)]
    tafe.tips2 = [row(f"88510000{i}", day, "1030", f"E-{i}", f"e {i}", "II") for i in range(2)]
    first = sync(admin, day)
    assert first["status"] == "done" and first["stats"]["complaints_created"] == 6
    before = len(tafe.pressed)
    second = sync(admin, day)
    assert second["status"] == "done"
    assert second["stats"].get("new_notifications", 0) == 0 and second["stats"].get("complaints_created", 0) == 0
    assert presses(tafe, before, ":link") == 0 and presses(tafe, before, ":hiddenCommand") == 0   # nothing read again
    for i in range(4):
        assert counted(f"88500000{i}") == 1


def test_an_interrupted_run_is_shown_as_such_and_can_be_continued(admin, tafe):
    from datetime import timedelta as td
    from app.db import SessionLocal
    from app.models import SyncRun
    from app.services.tafe_sync import create_run, run_json
    from app.db import utcnow
    day = date(2028, 2, 13)
    tafe.tips1 = [row("8860000001", day, "1000", "I-1", "interrupted")]
    with SessionLocal() as db:
        run = create_run(db, "manual-test-interrupted", "manual", day, day, ["1000", "1030"])
        run.status, run.heartbeat_at = "running", utcnow() - td(hours=3)   # the server stopped mid-run
        db.commit()
        rid = run.id
        assert run_json(db.get(SyncRun, rid))["status"] == "interrupted"
    runs = admin.get("/api/admin/sync/runs", headers=H).json()
    listed = runs if isinstance(runs, list) else runs.get("runs", runs.get("items", []))
    assert any(r["id"] == rid and r["status"] == "interrupted" for r in listed)
    done = admin.post(f"/api/admin/sync/runs/{rid}/continue", headers=H).json()
    assert done["status"] == "done" and stored("8860000001")["defects"] == ["interrupted"]


# ---------------------------------------------------------------- page-level checks (no portal needed)

def test_a_single_row_total_is_read_and_a_full_page_without_a_total_is_refused():
    from app.services.tafe.jsf import Form, TafePageError, parse_table
    from app.services.tafe.reader import search_reply_table
    t = "f:asyncTable"
    one = (f'<div><table id="{t}"><thead><tr><th>Notification No</th></tr></thead><tbody>'
           f'<tr id="{t}:__row0"><td>6000000001</td></tr></tbody></table><span>1 of 1</span></div>')
    assert parse_table(one).total == 1 and parse_table(one).total_shown
    ten = (f'<div><table id="{t}"><thead><tr><th>Notification No</th></tr></thead><tbody>'
           + "".join(f'<tr id="{t}:__row{i}"><td>60000000{i:02d}</td></tr>' for i in range(10)) + "</tbody></table></div>")
    form = Form(id="f", action="/x", fields={}, buttons={})

    class C:
        def debug(self, *a):
            pass
    with pytest.raises(TafePageError, match="not how many there are"):
        search_reply_table({"f": ten}, form, "TIPS I search", C())
    assert search_reply_table({"f": "<form id='f'>search page, no table</form>"}, form, "x", C()) is None
    with pytest.raises(TafePageError, match="neither a result table nor the search page"):
        search_reply_table({"other": "<p>something else</p>"}, form, "TIPS I search", C())


def test_response_time_rows_of_another_vendor_are_never_used(admin, tafe):
    day = date(2028, 2, 15)
    ours = row("8870000001", day, "1030", "V-1", "ours", "II")
    theirs = {**row("8870000002", day, "1030", "V-2", "not ours", "II"), "vendor": "XX9999"}
    tafe.tips2 = [ours, theirs]
    run = sync(admin, day)
    resp = step(run, "resp", "1030")
    assert run["status"] == "done", run.get("error")
    assert (resp["found"], resp["matched"], resp["other_vendors"]) == (1, 1, 1)
    assert stored("8870000002")["resp"] is None                   # the other vendor's response time: never attached
    assert any("1 row(s) of other vendor codes ignored" in line for line in run["log"])


def test_plant_1030_after_a_paged_plant_1000_search_is_read_in_full(admin, tafe):
    """Live on 16/12/2026: TAFE remembers the result table's position. Plant 1000 (11 TIPS I rows) paged to row 11,
    so the next search, plant 1030 (4 rows), started at row 11: TAFE sent no table and every sync read '0 found'
    for TIPS I at Doddaballapur. Every search now asks for row 1. Same for the response-time page, where TIPS II
    is searched after TIPS I, and for TIPS II, which is searched again before each report."""
    a, b = date(2028, 3, 1), date(2028, 3, 14)
    tafe.tips1 = ([row(f"96000{i:05d}", a, "1000", f"M-{i}", f"Madurai {i}") for i in range(11)]
                  + [row(f"96100{i:05d}", b, "1030", f"D-{i}", f"Doddaballapur {i}") for i in range(4)])
    tafe.tips2 = ([row(f"96200{i:05d}", a, "1000", f"N-{i}", f"Madurai II {i}", "II") for i in range(13)]
                  + [row(f"96300{i:05d}", b, "1030", f"E-{i}", f"Doddaballapur II {i}", "II") for i in range(2)])
    run = sync(admin, a, b)
    assert run["status"] == "done", run.get("error")
    found = {(s["level"], s["plant"]): s["found"] for s in run["steps"] if s["kind"] == "tips"}
    assert found == {("I", "1000"): 11, ("I", "1030"): 4, ("II", "1000"): 13, ("II", "1030"): 2}
    assert step(run, "resp", "1000")["found"] == 24 and step(run, "resp", "1030")["found"] == 6
    assert stored("9610000003")["defects"] == ["Doddaballapur 3"] and stored("9620000012")["defects"] == ["Madurai II 12"]
