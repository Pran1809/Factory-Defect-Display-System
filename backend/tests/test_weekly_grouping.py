"""Weekly Auto Sync (owner decisions, 18/12/2026):
  * runs once a week, Sunday 17:00 India time, reading the last 8 days (Sunday to Sunday)
  * one MULTI-defect complaint per part number; repeats of the same issue are cumulated (count, total quantity,
    every notification number); AI decides "same issue" (similar wording without AI)
  * at most 3 defects per complaint; issue 4 starts a second complaint for the part
  * next week's reports join the part's complaint while it is active; a NEW issue takes a published complaint off
    the TV until a person publishes it again; a repeat keeps it on and restarts its 3 weeks
  * published TAFE complaints leave the TV after 21 days (archived, restorable); manual ones never
  * re-reading the same notifications never counts anything twice
Notifications are made directly in the pytest database and the sync's complaint step is run on them (like
test_complaint_outcomes.py); the schedule is tested through the fake TAFE Channel."""
import json
import os
from datetime import date, datetime, time as dtime, timedelta

import pytest

from . import fake_tafe
from .conftest import H

def _now():
    from app.db import utcnow
    return utcnow()


DAY = date(2034, 6, 4)          # a Sunday; dates of this module are used by no other test
RUN_DAY = date(2031, 1, 2)      # no notification is dated here: each step's scope is exactly the numbers it lists


def _n(db, no, part, text, *, qty=2, day=DAY, plant="1000", lot="", status="OPEN"):
    from app.models import TafeNotification
    n = TafeNotification(notification_no=no, tips_level="I", notification_type="A1", notification_date=day,
                         part_number=part, part_desc="ASSY PIPE", plant=plant, qty=qty, uom="PC", status=status,
                         lot_no=lot, defect_texts=json.dumps([text] if text else []),
                         details_error=None if text else "TAFE's details had no defect text")
    db.add(n)
    db.flush()
    return n


@pytest.fixture
def step(admin):
    """step(key, make, seen) -> (result, stats): the complaint step of a run whose searches listed `seen`."""
    from app.db import SessionLocal
    from app.services import tafe_sync

    def run_step(key, make, seen):
        with SessionLocal() as db:
            make(db)
            run = tafe_sync.create_run(db, key, "manual", RUN_DAY, RUN_DAY, ["1000"])
            prog = json.loads(run.progress)
            prog["seen"] = list(seen)
            run.progress = json.dumps(prog)
            db.commit()
            stats, lines = {}, []
            result = tafe_sync._unit_complaints(db, run, stats, lines.append)
            run.status = "done"
            db.commit()
        return result, stats
    yield run_step


@pytest.fixture(autouse=True)
def no_ai_grouping(monkeypatch):
    """Grouping by wording unless a test switches the AI on (the fake AI answers every call)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "tafe_group_with_ai", False)


def complaints_for(part):
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.tafe_groups import group_key
    with SessionLocal() as db:
        rows = db.query(Complaint).filter_by(group_key=group_key(part)).order_by(Complaint.id).all()
        return [{"id": c.id, "code": c.complaint_code, "type": c.complaint_type, "status": c.status_code,
                 "expires_at": c.expires_at,
                 "parts": [{"id": p.id, "description": p.description, "qty": p.quantity_rejected,
                            "occurrences": p.occurrences} for p in c.parts],
                 "events": len(c.events)} for c in rows]


def detail(admin, cid):
    return admin.get(f"/api/admin/complaints/{cid}", headers=H).json()


# ---------------------------------------------------------------- grouping and cumulating

def test_one_multi_defect_complaint_per_part_with_repeats_cumulated(step, admin):
    def make(db):
        _n(db, "5610000001", "GW-1", "Weld leak at banjo joint", qty=2, plant="1000", lot="L1")
        _n(db, "5610000002", "GW-1", "Banjo joint weld leak", qty=3, plant="1030", lot="L2")   # same issue, reworded
        _n(db, "5610000003", "GW-1", "Thread damage on M12 nut", qty=1)                        # another issue
        _n(db, "5610000004", "GW-2", "Pipe bend flattened", qty=4)                             # another part
    nos = [f"561000000{i}" for i in range(1, 5)]
    r, stats = step("w-group", make, nos)
    assert (r["considered"], r["created"], r["failed"]) == (4, 4, 0)       # every notification counted once
    assert (stats["complaints_new"], stats["issues_added"], stats["repeats_merged"]) == (2, 3, 1)
    gw1 = complaints_for("GW-1")
    assert len(gw1) == 1 and gw1[0]["type"] == "multiple" and gw1[0]["status"] == "draft"
    leak, thread = gw1[0]["parts"]                    # the issue reported most comes first
    assert (leak["occurrences"], leak["qty"]) == (2, 5) and leak["description"] == "Weld leak at banjo joint"
    assert (thread["occurrences"], thread["qty"]) == (1, 1)
    d = detail(admin, gw1[0]["id"])
    from app.services.reference import plant_label
    assert d["plant"] == f"{plant_label('1000')}, {plant_label('1030')}"   # both plants reported it
    assert d["batch_number"] == "L1, L2"
    issue = next(i for i in d["tafe"]["issues"] if i["part_id"] == leak["id"])
    assert sorted(n["notification_no"] for n in issue["notifications"]) == ["5610000001", "5610000002"]
    assert d["tafe"]["grouped"] and d["tafe"]["notification_count"] == 3
    # the list and search find the complaint by ANY of its notification numbers
    found = admin.get("/api/admin/complaints?q=5610000002", headers=H).json()["items"]
    assert [x["id"] for x in found] == [gw1[0]["id"]] and found[0]["grouped"]
    assert len(complaints_for("GW-2")) == 1


def test_running_the_same_week_again_changes_nothing(step):
    nos = ["5610000001", "5610000002", "5610000003", "5610000004"]
    before = complaints_for("GW-1") + complaints_for("GW-2")
    for k in range(2):
        r, stats = step(f"w-again-{k}", lambda db: None, nos)
        assert (r["created"], r["updated"], r["unchanged"]) == (0, 0, 4)
        assert not stats.get("repeats_merged") and not stats.get("issues_added")
    assert complaints_for("GW-1") + complaints_for("GW-2") == before   # same counts, quantities, history


def test_a_tafe_change_updates_the_total_without_counting_twice(step):
    from app.db import SessionLocal
    from app.models import TafeNotification
    with SessionLocal() as db:
        db.query(TafeNotification).filter_by(notification_no="5610000002").one().qty = 7   # TAFE corrected it
        db.commit()
    r, _ = step("w-change", lambda db: None, ["5610000001", "5610000002"])
    assert (r["created"], r["updated"], r["unchanged"]) == (0, 1, 1)
    leak = complaints_for("GW-1")[0]["parts"][0]
    assert (leak["occurrences"], leak["qty"]) == (2, 9)                  # 2 + 7, still two reports


def test_more_than_three_issues_start_a_second_complaint(step):
    texts = ["Crack near flange", "Paint peeling on surface", "Burr inside pipe end", "Wrong thread pitch",
             "Missing O-ring groove"]

    def make(db):
        for i, t in enumerate(texts):
            _n(db, f"562000000{i}", "GW-3", t, qty=10 - i)
    r, stats = step("w-cap", make, [f"562000000{i}" for i in range(5)])
    assert r["created"] == 5 and stats["complaints_new"] == 2 and stats["issues_added"] == 5
    first, second = complaints_for("GW-3")
    assert [p["description"] for p in first["parts"]] == texts[:3]        # biggest quantities in the first
    assert [p["description"] for p in second["parts"]] == texts[3:]
    assert {first["type"], second["type"]} == {"multiple"}


def test_reports_without_text_are_one_issue(step):
    def make(db):
        _n(db, "5630000001", "GW-4", "", qty=1)
        _n(db, "5630000002", "GW-4", "", qty=2)
    step("w-notext", make, ["5630000001", "5630000002"])
    (c,) = complaints_for("GW-4")
    (p,) = c["parts"]
    assert p["occurrences"] == 2 and p["qty"] == 3 and p["description"].startswith("[Waiting")


# ---------------------------------------------------------------- next week

def test_next_week_repeat_keeps_it_on_the_tv_and_restarts_its_time(step, admin):
    from app.db import SessionLocal
    from app.models import Complaint
    (c,) = complaints_for("GW-2")
    assert admin.post(f"/api/admin/complaints/{c['id']}/publish", headers=H).status_code == 200
    with SessionLocal() as db:            # published 10 days ago
        row = db.get(Complaint, c["id"])
        row.expires_at = row.expires_at - timedelta(days=10)
        db.commit()
        old_expiry = row.expires_at
    r, stats = step("w-next-repeat", lambda db: _n(db, "5610000005", "GW-2", "Pipe bend flattened at clamp",
                                                     qty=1, day=DAY + timedelta(days=7)), ["5610000005"])
    assert r["created"] == 1 and stats["repeats_merged"] == 1 and not stats.get("complaints_new")
    (c,) = complaints_for("GW-2")
    assert c["status"] == "published" and c["parts"][0]["occurrences"] == 2 and c["parts"][0]["qty"] == 5
    assert c["expires_at"] > old_expiry + timedelta(days=9)              # a full 3 weeks again from now


def test_next_week_new_issue_takes_it_off_the_tv_for_review(step, admin):
    (c,) = complaints_for("GW-2")
    r, stats = step("w-next-new", lambda db: _n(db, "5610000006", "GW-2", "Nut cracked during torque",
                                                  day=DAY + timedelta(days=7)), ["5610000006"])
    assert stats["issues_added"] == 1 and stats["taken_off_tv"] == 1
    (c,) = complaints_for("GW-2")
    assert c["status"] == "unpublished" and len(c["parts"]) == 2
    from app.db import SessionLocal
    from app.models import PublicationEvent
    with SessionLocal() as db:
        ev = db.query(PublicationEvent).filter_by(complaint_id=c["id"], action="auto_unpublished").all()
        assert ev and "NEW issue" in ev[-1].note
    feed = admin.get("/api/public/display").json()["complaints"]
    assert c["id"] not in [x["id"] for x in feed]                         # not on the TV until published again
    assert admin.post(f"/api/admin/complaints/{c['id']}/publish", headers=H).status_code == 200


def test_a_full_complaint_sends_a_new_issue_to_a_new_complaint(step):
    before = complaints_for("GW-3")
    r, stats = step("w-full", lambda db: _n(db, "5620000009", "GW-3", "Hose clamp missing"), ["5620000009"])
    after = complaints_for("GW-3")
    assert stats["issues_added"] == 1
    # the first complaint is full (3); the second had room (2): it gets the new issue
    assert [len(c["parts"]) for c in after] == [3, 3] and len(after) == len(before)


# ---------------------------------------------------------------- AI decides "same issue"

def test_ai_decides_which_reports_are_the_same_issue(step, admin, fake_anthropic, monkeypatch):
    from app.config import get_settings
    fake, _ = fake_anthropic
    monkeypatch.setattr(get_settings(), "tafe_group_with_ai", True)
    monkeypatch.setattr(get_settings(), "tafe_auto_ai", True)
    fake.mode, fake.requests[:] = "ok", []
    fake.reply = json.dumps({"R1": "N1", "R2": "N1", "R3": "N2"})   # wording differs, but R1 and R2 are one issue

    def make(db):
        _n(db, "5640000001", "GW-5", "Oil seepage at brazed joint")
        _n(db, "5640000002", "GW-5", "Leakage observed near braze")
        _n(db, "5640000003", "GW-5", "Bend angle out of spec")
    r, stats = step("w-ai", make, ["5640000001", "5640000002", "5640000003"])
    assert stats.get("grouped_by_ai") == 1
    (c,) = complaints_for("GW-5")
    assert [p["occurrences"] for p in c["parts"]] == [2, 1]
    prompt = next(x for x in fake.requests if "EXISTING ISSUES" in str(x["body"]))
    assert "Part number: GW-5" in prompt["body"]["messages"][0]["content"]


def test_an_unusable_ai_answer_falls_back_to_wording(step, fake_anthropic, monkeypatch):
    from app.config import get_settings
    fake, _ = fake_anthropic
    monkeypatch.setattr(get_settings(), "tafe_group_with_ai", True)
    monkeypatch.setattr(get_settings(), "tafe_auto_ai", True)
    fake.mode, fake.reply = "ok", json.dumps({"R1": "E999"})            # invents an issue, misses R2

    def make(db):
        _n(db, "5650000001", "GW-6", "Crack at weld toe")
        _n(db, "5650000002", "GW-6", "Crack at weld toe")
    r, stats = step("w-ai-bad", make, ["5650000001", "5650000002"])
    assert r["created"] == 2 and stats.get("grouped_by_wording") == 1
    (c,) = complaints_for("GW-6")
    assert [p["occurrences"] for p in c["parts"]] == [2]


def test_wording_rule():
    from app.services.tafe_groups import similar
    assert similar("Weld leak at banjo joint", "Banjo joint weld leak")
    assert similar("Thread damage M5", "thread damage m5.")
    assert not similar("Thread damage M5", "Thread damage M6")          # a different thread is another issue
    assert not similar("Crack near flange", "Paint peeling on surface")
    assert similar("", "") and not similar("", "Crack")


# ---------------------------------------------------------------- expiry

def test_publishing_sets_three_weeks_for_tafe_and_none_for_manual(admin):
    from .conftest import new_complaint
    (c,) = complaints_for("GW-4")
    admin.put(f"/api/admin/parts/{c['parts'][0]['id']}", json={"description": "Probable crack"}, headers=H)
    assert admin.post(f"/api/admin/complaints/{c['id']}/publish", headers=H).status_code == 200
    (c,) = complaints_for("GW-4")
    left = c["expires_at"] - _now()
    # MySQL DATETIME keeps whole seconds and ROUNDS, so the stored time can be up to half a second later
    assert timedelta(days=20, hours=23) < left <= timedelta(days=21, seconds=1)
    m = new_complaint(admin).json()
    admin.post(f"/api/admin/complaints/{m['id']}/publish", headers=H)
    assert detail(admin, m["id"])["status"] == "published"
    from app.db import SessionLocal
    from app.models import Complaint
    with SessionLocal() as db:
        assert db.get(Complaint, m["id"]).expires_at is None              # manual complaints never expire


def test_an_expired_complaint_leaves_the_tv_at_once_and_is_archived_by_the_sync(step, admin):
    from app.db import SessionLocal
    from app.models import Complaint
    (c,) = complaints_for("GW-4")
    assert c["id"] in [x["id"] for x in admin.get("/api/public/display").json()["complaints"]]
    with SessionLocal() as db:
        db.get(Complaint, c["id"]).expires_at = _now() - timedelta(minutes=1)
        db.commit()
    assert c["id"] not in [x["id"] for x in admin.get("/api/public/display").json()["complaints"]]
    _, stats = step("w-expire", lambda db: None, [])
    assert stats.get("complaints_expired", 0) >= 1
    (c,) = complaints_for("GW-4")
    assert c["status"] == "archived"
    d = detail(admin, c["id"])
    assert d["archived_at"]
    # restorable like any archived complaint
    assert admin.post(f"/api/admin/complaints/{c['id']}/restore", headers=H).status_code == 200


def test_an_older_tafe_complaint_without_a_stored_time_expires_from_its_publishing():
    from app.models import PUBLISHED, Complaint
    from app.services.tafe_groups import is_expired
    old = Complaint(source="tafe", status_code=PUBLISHED, published_at=_now() - timedelta(days=22))
    fresh = Complaint(source="tafe", status_code=PUBLISHED, published_at=_now() - timedelta(days=5))
    manual = Complaint(source="manual", status_code=PUBLISHED, published_at=_now() - timedelta(days=400))
    assert is_expired(old) and not is_expired(fresh) and not is_expired(manual)


# ---------------------------------------------------------------- a removed defect does not come back

def test_a_removed_defect_does_not_come_back(step, admin):
    first, second = complaints_for("GW-3")
    victim = second["parts"][-1]
    assert admin.delete(f"/api/admin/parts/{victim['id']}", headers=H).status_code == 200
    r, _ = step("w-removed", lambda db: None, ["5620000009"])
    assert r["skipped"] == {"deleted": 1}
    assert [len(c["parts"]) for c in complaints_for("GW-3")] == [3, 2]


# ---------------------------------------------------------------- the weekly schedule

def test_weekly_slot_is_sunday_five_pm_and_reads_eight_days():
    from app.services.tafe_sync import IST, current_slot, next_scheduled, scheduled_range
    sun = lambda h, m: datetime(2034, 6, 4, h, m, tzinfo=IST)
    assert current_slot(sun(16, 59), "17:00", "sun") is None
    assert current_slot(sun(17, 0), "17:00", "sun").hour == 17
    assert current_slot(sun(20, 45), "17:00", "sun").hour == 17          # 4 hours to start, continue or retry
    assert current_slot(sun(21, 30), "17:00", "sun") is None
    assert current_slot(datetime(2034, 6, 3, 17, 30, tzinfo=IST), "17:00", "sun") is None   # Saturday
    assert scheduled_range(sun(17, 5)) == (date(2034, 5, 28), date(2034, 6, 4))         # Sunday to Sunday
    assert next_scheduled(datetime(2034, 6, 1, 9, 0, tzinfo=IST)) == sun(17, 0)          # Thursday -> Sunday


def test_vercel_calls_the_sync_on_sunday_evening_inside_the_slot():
    root = os.path.join(os.path.dirname(__file__), "..", "..", "vercel.json")
    crons = json.load(open(root))["crons"]
    assert crons and all(c["path"] == "/api/cron/tafe-sync" for c in crons)
    for c in crons:
        minute, hour, dom, month, dow = c["schedule"].split()
        assert (dom, month, dow) == ("*", "*", "0")                       # Sundays only
        ist = (int(hour) * 60 + int(minute) + 330) / 60                   # UTC -> India time
        assert 17 <= ist < 21                                              # 17:00 .. 20:59 India time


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
    st.tips1, st.tips2, st.duplicate_first = [], [], False
    yield st
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()


def _row(no, day, part, defect, plant="1000"):
    return {"no": no, "type": "A1", "date": day.strftime("%d/%m/%Y"), "part": part, "desc": "PIPE ASSY", "qty": 2,
            "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "", "defects": [defect], "whys": ["w"]}


def test_the_weekly_auto_sync_end_to_end(admin, tafe):
    from app.db import SessionLocal
    from app.services.tafe_sync import IST, run_json, scheduled_tick
    from app.config import get_settings
    get_settings().tafe_group_with_ai = False
    sunday = date(2034, 7, 9)
    tafe.tips1 = [_row("5660000001", sunday - timedelta(days=6), "GW-7", "Weld spatter on flange"),
                  _row("5660000002", sunday - timedelta(days=2), "GW-7", "Weld spatter on the flange", "1030"),
                  _row("5660000003", sunday, "GW-8", "Pipe dented")]
    tafe.tips2 = []

    def tick(d, hh, mm):
        with SessionLocal() as db:
            run = scheduled_tick(db, now=datetime.combine(d, dtime(hh, mm), IST))
            return run_json(run) if run else None
    assert tick(sunday - timedelta(days=1), 17, 30) is None             # Saturday: nothing
    assert tick(sunday, 16, 30) is None                                  # before 17:00: nothing
    run = tick(sunday, 17, 5)
    assert run["status"] == "done", run["log"]
    assert (run["date_from"], run["date_to"]) == ((sunday - timedelta(days=7)).isoformat(), sunday.isoformat())
    assert any("Weekly Auto Sync: 02/07/2034 to 09/07/2034" in line for line in run["log"])
    assert run["stats"]["complaints_created"] == 3 and run["stats"]["complaints_new"] == 2
    assert [p["occurrences"] for p in complaints_for("GW-7")[0]["parts"]] == [2]
    again = tick(sunday, 18, 0)                                          # the 18:00 call: already done
    assert again["run_key"] == run["run_key"] and again["status"] == "done"
    status = admin.get("/api/admin/sync/status", headers=H).json()
    assert status["schedule_scope"] == "weekly" and status["weekday"] == "Sunday" and status["times"] == ["17:00"]
    assert status["weekly_days"] == 8 and status["issues_per_complaint"] == 3 and status["expiry_days"] == 21


# ---------------------------------------------------------------- 18/12 live run: complaints deleted during a sync

def test_ai_step_skips_a_complaint_deleted_while_it_runs(step, monkeypatch):
    """Live case: an admin deleted a complaint while the AI step worked on it -> the run crashed (StaleDataError).
    Now that complaint is skipped with a note and the others are processed."""
    from sqlalchemy import delete
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services import tafe_complaints, tafe_sync, translation_settings
    nos = ["5670000001", "5670000002"]
    step("w-del-ai", lambda db: (_n(db, nos[0], "GW-9A", "Weld leak"), _n(db, nos[1], "GW-9B", "Dent on bend")), nos)
    victim = complaints_for("GW-9A")[0]["id"]
    monkeypatch.setattr(get_settings(), "tafe_auto_ai", True)
    monkeypatch.setattr(get_settings(), "ai_estimate_description", False)
    monkeypatch.setattr(translation_settings, "auto_generate", lambda db: False)
    done = []

    def ai_process(db, c, translate=True):
        if c.id == victim:                       # a person deletes it at this very moment
            with SessionLocal() as other:
                other.execute(delete(Complaint).where(Complaint.id == victim))
                other.commit()
            c.parts[0].description = "tidied"
            db.flush()                           # -> StaleDataError, as on 18/12
        done.append(c.id)
        return []
    monkeypatch.setattr(tafe_sync, "ai_process", ai_process)
    monkeypatch.setattr(tafe_sync, "needs_ai", lambda c: True)
    monkeypatch.setattr("app.services.translator.ai_status", lambda: {"available": True})
    with SessionLocal() as db:
        run = tafe_sync.create_run(db, "w-del-ai-run", "manual", RUN_DAY, RUN_DAY, ["1000"])
        prog = json.loads(run.progress)
        prog["seen"] = nos
        run.progress = json.dumps(prog)
        db.commit()
        lines = []
        assert tafe_sync._unit_ai(db, run, {}, lines.append, None) is True     # finished, not crashed
        run.status = "done"
        db.commit()
    assert done == [complaints_for("GW-9B")[0]["id"]]                       # the other complaint was processed
    assert any(f"complaint {victim} skipped: it was deleted during the sync" in x for x in lines)


def test_grouping_figures_come_from_the_final_outcomes():
    """After a retry the summary showed '0 created' next to '3 new complaints': the figures now follow the final
    outcome of every notification."""
    from app.db import SessionLocal
    from app.services.tafe_groups import grouping_totals
    with SessionLocal() as db:
        from app.models import TafeNotification
        gw1 = complaints_for("GW-1")[0]
        nos = ["5610000001", "5610000002", "5610000003"]   # one complaint: leak x2 + thread
        parts = {p["id"] for p in gw1["parts"][:2]}
        made = grouping_totals(db, {no: "created" for no in nos}, [gw1["id"]], parts)
        assert made == {"complaints_new": 1, "issues_added": 2, "repeats_merged": 1}
        later = grouping_totals(db, {no: "deleted" for no in nos}, [gw1["id"]], parts)   # deleted before a retry
        assert later == {"complaints_new": 0, "issues_added": 0, "repeats_merged": 0}


def test_deleted_complaints_can_be_allowed_back(step, admin):
    from app.db import SessionLocal
    from app.models import SyncRun, TafeNotification
    from app.services import tafe_sync
    no = "5680000001"
    step("w-back-1", lambda db: _n(db, no, "GW-10", "Burr at pipe end"), [no])
    (c,) = complaints_for("GW-10")
    assert admin.delete(f"/api/admin/complaints/{c['id']}", headers=H).status_code == 200
    r, _ = step("w-back-2", lambda db: None, [no])
    assert r["skipped"] == {"deleted": 1}                                     # deleted on purpose: not made again
    with SessionLocal() as db:                                                # the run that skipped it
        run = tafe_sync.create_run(db, "w-back-run", "manual", DAY, DAY, ["1000"])
        prog = json.loads(run.progress)
        prog["outcomes"] = {no: "deleted"}
        run.progress = json.dumps(prog)
        run.status = "done"
        db.commit()
        rid = run.id
    res = admin.post(f"/api/admin/sync/runs/{rid}/restore-deleted", headers=H)
    assert res.status_code == 200 and res.json()["restored"] == 1 and res.json()["notification_nos"] == [no]
    with SessionLocal() as db:
        assert "_dismissed" not in json.loads(db.query(TafeNotification).filter_by(notification_no=no).one().detail or "{}")
        assert any("may become complaints again" in line for line in (db.get(SyncRun, rid).log or "").splitlines())
    r, _ = step("w-back-3", lambda db: None, [no])
    assert r["created"] == 1 and len(complaints_for("GW-10")) == 1          # made again, once
    assert admin.post(f"/api/admin/sync/runs/{rid}/restore-deleted", headers=H).json()["restored"] == 0


# ---------------------------------------------------------------- TAFE complaints nobody published: ARCHIVED (never deleted)

def _age(cid, days):
    """Make the complaint's last change `days` days old."""
    from app.db import SessionLocal
    from app.models import Complaint
    with SessionLocal() as db:
        c = db.get(Complaint, cid)
        c.updated_at = c.created_at = _now() - timedelta(days=days)
        db.commit()


def _media_files(cid):
    """(media rows, stored files that exist) of a complaint."""
    from pathlib import Path
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import MediaAttachment
    with SessionLocal() as db:
        rows = db.query(MediaAttachment).filter_by(complaint_id=cid).all()
        names = [m.stored_filename for m in rows]
    root = Path(get_settings().upload_path)
    return len(names), sum((root / n).exists() for n in names)


def test_a_draft_nobody_published_for_a_week_is_archived_with_everything_kept(step, admin):
    from app.db import SessionLocal
    from app.models import Complaint, PublicationEvent, TafeNotification
    from .conftest import add_media, image_bytes
    no = "5690000001"
    step("w-stale-1", lambda db: _n(db, no, "GW-11", "Crack at weld"), [no])
    (c,) = complaints_for("GW-11")
    assert detail(admin, c["id"])["archive_after"]                           # the notice date is shown
    part_id = c["parts"][0]["id"]
    up = add_media(admin, c["id"], [("a.jpg", image_bytes(), "image/jpeg"), ("b.jpg", image_bytes(color=(1, 2, 3)), "image/jpeg")],
                   part_id=part_id, label="defective")
    assert up.status_code == 201, up.text
    assert _media_files(c["id"]) == (2, 2)
    _age(c["id"], 6)
    step("w-stale-2", lambda db: None, [])
    assert complaints_for("GW-11")[0]["status"] == "draft"                    # 6 days: untouched
    _age(c["id"], 7)
    r, stats = step("w-stale-3", lambda db: None, [])
    (a,) = complaints_for("GW-11")                                            # still there: archived, not deleted
    assert a["id"] == c["id"] and a["status"] == "archived" and stats["drafts_archived"] >= 1
    assert "drafts_deleted" not in stats and r["auto_deleted_nos"] == []
    assert _media_files(c["id"]) == (2, 2)                                    # photos: rows AND files kept
    assert a["parts"][0]["description"] == c["parts"][0]["description"]       # the text is kept
    with SessionLocal() as db:
        n = db.query(TafeNotification).filter_by(notification_no=no).one()
        assert n.complaint_id == c["id"] and not json.loads(n.detail or "{}").get("_dismissed")   # still linked
        ev = db.query(PublicationEvent).filter_by(complaint_id=c["id"], action="auto_archived").one()
        assert ev.to_status == "archived" and ev.admin_id is None and "Nothing was deleted" in ev.note
        assert db.query(PublicationEvent).filter_by(complaint_id=c["id"], action="created_from_tafe").count() == 1  # history kept
    r, _ = step("w-stale-4", lambda db: None, [no])                          # TAFE lists it again: not made twice
    assert len(complaints_for("GW-11")) == 1 and r["created"] == 0

    # Sync page: shown under Archived, with the reason; restored from there
    lst = admin.get("/api/admin/sync/complaints?state=archived", headers=H).json()
    row = next(x for x in lst["items"] if x["id"] == c["id"])
    assert row["state"] == "archived" and row["archive_reason"] == "not published in time" and row["can_restore"]
    assert row["media"] == 2 and row["notifications"] == 1 and lst["counts"]["archived"] >= 1
    res = admin.post(f"/api/admin/complaints/{c['id']}/restore", headers=H)
    assert res.status_code == 200 and res.json()["status"] == "unpublished"    # restored, NOT straight onto the TV
    assert _media_files(c["id"]) == (2, 2)
    pend = admin.get("/api/admin/sync/complaints?state=pending", headers=H).json()
    (row,) = [x for x in pend["items"] if x["id"] == c["id"]]
    assert date.fromisoformat(row["archive_after"]) > date.today()             # a fresh period starts
    r, _ = step("w-stale-5", lambda db: None, [])                             # so the next sync leaves it alone
    assert complaints_for("GW-11")[0]["status"] == "unpublished"
    with SessionLocal() as db:
        assert db.get(Complaint, c["id"]).status_code == "unpublished"


def test_a_new_report_gives_a_draft_another_week(step):
    nos = ["5690000011", "5690000012"]
    step("w-renew-1", lambda db: _n(db, nos[0], "GW-12", "Paint peeling"), nos[:1])
    (c,) = complaints_for("GW-12")
    _age(c["id"], 9)                                                          # old, but TAFE reports it again now
    r, _ = step("w-renew-2", lambda db: _n(db, nos[1], "GW-12", "Paint peeling off"), nos[1:])
    (c,) = complaints_for("GW-12")
    assert c["parts"][0]["occurrences"] == 2 and c["status"] == "draft"       # kept active, with the new report


def test_unpublished_tafe_complaints_are_archived_too_but_manual_and_published_ones_stay(step, admin):
    from app.db import SessionLocal
    from app.models import Complaint
    from .conftest import new_complaint
    off = "5690000021"
    step("w-off-1", lambda db: _n(db, off, "GW-13", "Bend flattened"), [off])
    (t,) = complaints_for("GW-13")
    with SessionLocal() as db:
        db.get(Complaint, t["id"]).status_code = "unpublished"               # taken off the TV, never published again
        db.commit()
    on = "5690000022"
    step("w-on-1", lambda db: _n(db, on, "GW-14", "Burr inside"), [on])
    (p,) = complaints_for("GW-14")
    admin.put(f"/api/admin/parts/{p['parts'][0]['id']}", json={"description": "Burr inside the pipe end"}, headers=H)
    assert admin.post(f"/api/admin/complaints/{p['id']}/publish", headers=H).status_code == 200
    manual = new_complaint(admin).json()["id"]                                # typed in by hand, a draft
    for cid in (t["id"], p["id"], manual):
        _age(cid, 30)
    step("w-off-2", lambda db: None, [])
    assert [x["status"] for x in complaints_for("GW-13")] == ["archived"]     # unpublished TAFE: archived, kept
    assert complaints_for("GW-14")[0]["status"] == "published"                # published: stays (expiry rule)
    with SessionLocal() as db:
        assert db.get(Complaint, manual).status_code == "draft"               # manual draft: never touched


def test_last_sundays_drafts_are_archived_at_this_sundays_sync():
    from app.models import DRAFT, Complaint
    from app.services.tafe_groups import archive_after
    sunday_1705_ist = datetime(2034, 6, 4, 11, 35)                            # UTC
    c = Complaint(source="tafe", status_code=DRAFT, updated_at=sunday_1705_ist, created_at=sunday_1705_ist)
    assert archive_after(c) == date(2034, 6, 11)                              # the next Sunday, whatever the minute
    assert archive_after(Complaint(source="manual", status_code=DRAFT, updated_at=sunday_1705_ist)) is None


def test_sync_page_states_pending_published_expired_archived(step, admin):
    """The Sync page list tells the four states apart; restore works for archived AND expired complaints."""
    from app.db import SessionLocal
    from app.models import Complaint
    nos = ["5690000041", "5690000042", "5690000043", "5690000044"]
    for no, part, text in zip(nos, ["GW-41", "GW-42", "GW-43", "GW-44"], ["Dent", "Scratch", "Rust", "Gap"]):
        step(f"w-st-{no}", lambda db, no=no, part=part, text=text: _n(db, no, part, text), [no])
    ids = {k: complaints_for(k)[0]["id"] for k in ("GW-41", "GW-42", "GW-43", "GW-44")}
    for k in ("GW-42", "GW-43"):
        assert admin.post(f"/api/admin/complaints/{ids[k]}/publish", headers=H).status_code == 200
    assert admin.post(f"/api/admin/complaints/{ids['GW-44']}/archive", headers=H).status_code == 200   # by a person
    with SessionLocal() as db:                                                # GW-43's time on the TV is over
        db.get(Complaint, ids["GW-43"]).expires_at = _now() - timedelta(minutes=1)
        db.commit()
    step("w-st-expire", lambda db: None, [])                                  # the sync archives the expired one

    def state(cid):
        for st in ("pending", "published", "expired", "archived"):
            rows = admin.get(f"/api/admin/sync/complaints?state={st}", headers=H).json()["items"]
            if any(x["id"] == cid for x in rows):
                return st, next(x for x in rows if x["id"] == cid)
        return None, None
    assert state(ids["GW-41"])[0] == "pending"
    assert state(ids["GW-42"])[0] == "published" and state(ids["GW-42"])[1]["expires_at"]
    st, row = state(ids["GW-43"])
    assert st == "expired" and row["archive_reason"] == "expired on the TV" and row["can_restore"]
    st, row = state(ids["GW-44"])
    assert st == "archived" and row["archive_reason"] == "archived by a person"
    assert admin.get("/api/admin/sync/complaints?state=nonsense", headers=H).status_code == 422
    assert admin.post(f"/api/admin/complaints/{ids['GW-43']}/restore", headers=H).json()["status"] == "unpublished"
    assert state(ids["GW-43"])[0] == "pending"


def test_sync_page_list_is_admin_only(admin):
    anon = admin.__class__(admin.app)                                         # a client that is not signed in
    assert anon.get("/api/admin/sync/complaints", headers=H).status_code == 401
