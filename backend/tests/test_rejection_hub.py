"""Rejection Hub: TAFE sync (against a stand-in TAFE Channel), field locks, history import, analytics,
process documents (the AI root-cause suggestion was removed)."""
import io
import json
import os
from datetime import date, datetime, timedelta

import pytest
from openpyxl import Workbook

from . import fake_tafe
from .conftest import H

TODAY = date.today()


def ddmm(days_ago):
    return (TODAY - timedelta(days=days_ago)).strftime("%d/%m/%Y")


@pytest.fixture(scope="module")
def tafe(admin):
    from app.config import get_settings
    server, url = fake_tafe.start()
    old = {k: os.environ.get(k) for k in ("TAFE_URL", "TAFE_USER", "TAFE_PASS", "TAFE_AUTO_AI", "TAFE_DEBUG_DIR")}
    os.environ.update({"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                       "TAFE_DEBUG_DIR": ""})
    get_settings.cache_clear()
    st = fake_tafe.STATE
    st.tips1 = [
        {"no": "6000310814", "type": "A1", "date": ddmm(10), "part": "1826A12301", "desc": "ASSY. PIPE", "qty": 1,
         "lot": "000000000000", "plant": "1030", "rtype": "Assembly Rejection", "status": "",
         "defects": ["flanse cylinder welding inclined"],
         "root": {"ROOT_CAUSE": "Fixture locator worn at op 90", "CAPA": "Locator replaced, daily check added"}},
        {"no": "6000310733", "type": "A1", "date": ddmm(12), "part": "2439A0390160", "desc": "FRAME ASSY", "qty": 2,
         "lot": "LOT-7", "plant": "1030", "rtype": "Assembly Rejection", "status": "", "defects": ["Banjo welding joint area leak observed"]},
    ] + [
        {"no": f"60003200{i:02d}", "type": "A5", "date": ddmm(20), "part": f"3216A0{i:04d}", "desc": "PIPE", "qty": i,
         "lot": "", "plant": "1000", "rtype": "Receiving", "status": "", "defects": [f"Thread damage M{i}"]}
        for i in range(1, 13)   # 12 rows: more than one page of 10
    ]
    st.tips2 = [{"no": "220013456", "type": "N7", "date": ddmm(8), "part": "1826A12301", "desc": "ASSY. PIPE", "qty": 10,
                 "lot": "000000000000", "plant": "1030", "rtype": "Rework", "status": "PENDING WITH VENDOR",
                 "defects": ["Pitch distance oversize"], "whys": ["Bending program offset", "No first-off check"]}]
    # TAFE complaints other test modules already left in the shared test database: the counts below are this
    # module's own (so the result does not depend on the order the modules run in)
    st.before_tafe = admin.get("/api/admin/complaints?source=tafe&page_size=1", headers=H).json()["total"]
    st.before_analytics_tafe = admin.get("/api/admin/analytics", headers=H).json()["totals"]["from_tafe"]
    yield st
    server.shutdown()
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    get_settings.cache_clear()


ALLOWED_PRESSES = (":htmlCommandButton2", ":htmlCommandButton3", ":button", ":link", ":hiddenCommand")


def test_sync_reads_tafe_and_creates_draft_complaints(admin, tafe):
    tafe.duplicate_first = True   # the real TAFE list showed one notification on two rows
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "done", run["log"]
    assert run["stats"]["listed"] == 15 and run["stats"]["details_read"] == 15
    assert run["stats"]["complaints_created"] == 15          # every notification counted in a complaint ...
    assert any("more than once" in line for line in run["log"])
    # read-only: only View-only buttons, searches, paging and View Details were ever pressed
    assert tafe.pressed and all(p.endswith(ALLOWED_PRESSES) for p in tafe.pressed), tafe.pressed
    assert not any(p.endswith((":htmlCommandButton", ":htmlCommandButton1")) for p in tafe.pressed)

    # ... but ONE complaint per part number: 1826A12301 has two different TAFE issues (TIPS I + TIPS II) -> 14
    lst = admin.get("/api/admin/complaints?source=tafe&page_size=100", headers=H).json()
    assert lst["total"] - tafe.before_tafe == 14
    row = next(x for x in lst["items"] if "6000310814" in x["notification_nos"])
    assert row["status"] == "draft" and row["needs_photos"] and row["complaint_type"] == "multiple" and row["grouped"]
    assert sorted(row["notification_nos"]) == ["220013456", "6000310814"] and row["part_count"] == 2
    d = admin.get(f"/api/admin/complaints/{row['id']}", headers=H).json()
    assert d["plant"] == "Doddaballapur Plant - 1030"
    p = _part(d, "6000310814")
    assert p["part_number"] == "1826A12301"
    assert p["description"] == "flanse cylinder welding inclined"   # AI off: TAFE text as it is
    assert p["quantity_rejected"] == 1 and p["occurrences"] == 1
    n = _issue(d, "6000310814")["notifications"][0]
    assert n["detail"]["fields"]["root_cause"] == "Fixture locator worn at op 90"
    assert n["resp_days"]["days_containment"] == "2"
    assert _part(d, "220013456")["description"] == "Pitch distance oversize"
    n2 = _issue(d, "220013456")["notifications"][0]
    assert n2["tips_level"] == "II" and n2["detail"]["tables"]["five_why"]["rows"][0] == ["Bending program offset"]


def test_second_sync_does_not_duplicate_and_reads_no_details_again(admin, tafe):
    before = len(tafe.pressed)
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H).json()
    assert run["status"] == "done"
    assert run["stats"]["complaints_created"] == 0 and run["stats"]["details_read"] == 0
    assert not any(p.endswith(":link") for p in tafe.pressed[before:])
    assert admin.get("/api/admin/complaints?source=tafe", headers=H).json()["total"] - tafe.before_tafe == 14


def _complaint(admin, no):
    items = admin.get(f"/api/admin/complaints?q={no}", headers=H).json()["items"]
    return admin.get(f"/api/admin/complaints/{items[0]['id']}", headers=H).json()


def _issue(d, no):
    """The TAFE issue (defect) of a grouped complaint that notification `no` was counted in."""
    return next(i for i in d["tafe"]["issues"] if any(n["notification_no"] == no for n in i["notifications"]))


def _part(d, no):
    pid = _issue(d, no)["part_id"]
    return next(p for p in d["parts"] if p["id"] == pid)


def test_edited_field_is_locked_and_tafe_change_becomes_a_conflict(admin, tafe):
    d = _complaint(admin, "6000310814")
    pid = _part(d, "6000310814")["id"]
    key = f"part.description@{pid}"      # each defect of a grouped complaint has its own lock
    r = admin.put(f"/api/admin/parts/{pid}", json={"description": "Flange of the cylinder welded at an angle"}, headers=H)
    assert r.status_code == 200
    assert key in r.json()["tafe"]["locked"] and r.json()["tafe"]["labels"][key] == "Defect description (defect 2)"
    # TAFE changes both the qty (not locked) and the defect text (locked); details are read again (status changed)
    n = tafe.tips1[0]
    n["qty"], n["status"], n["defects"] = 3, "CLOSED", ["flange cylinder welding inclined 5 deg"]
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H).json()
    assert run["status"] == "done"
    d = _complaint(admin, "6000310814")
    p = _part(d, "6000310814")
    assert p["quantity_rejected"] == 3                                  # unlocked: updated
    assert p["description"] == "Flange of the cylinder welded at an angle"   # locked: kept
    assert d["tafe"]["conflicts"][key]["tafe"] == "flange cylinder welding inclined 5 deg"
    assert _part(d, "220013456")["description"] == "Pitch distance oversize"   # the other defect is untouched
    # the person chooses TAFE's new text: applied, unlocked, conflict gone
    r = admin.post(f"/api/admin/complaints/{d['id']}/tafe/use-tafe", json={"field": key}, headers=H)
    assert r.status_code == 200
    d = r.json()
    assert _part(d, "6000310814")["description"] == "flange cylinder welding inclined 5 deg"
    assert key not in d["tafe"]["locked"] and not d["tafe"]["conflicts"]


def test_session_expiry_signs_in_again(admin, tafe):
    tafe.expire_next_ajax = True
    logins = tafe.logins
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H).json()
    assert run["status"] == "done", run["log"]
    assert tafe.logins >= logins + 2
    assert any("signing in again" in line for line in run["log"])


def test_wrong_password_fails_cleanly(admin, tafe):
    from app.config import get_settings
    os.environ["TAFE_PASS"] = "wrong"
    get_settings.cache_clear()
    try:
        run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 5}, headers=H).json()
        assert run["status"] == "failed" and "did not accept the sign-in" in run["error"]
        assert "wrong" not in json.dumps(run)
    finally:
        os.environ["TAFE_PASS"] = "secret-pass"
        get_settings.cache_clear()


def test_waiting_placeholder_blocks_publishing(admin, tafe):
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.tafe_complaints import PENDING_DESC
    d = _complaint(admin, "6000320001")
    with SessionLocal() as db:
        c = db.get(Complaint, d["id"])
        c.parts[0].description = PENDING_DESC
        db.commit()
    r = admin.post(f"/api/admin/complaints/{d['id']}/publish", headers=H)
    assert r.status_code == 409 and "not come from TAFE" in " ".join(r.json()["blockers"])


def test_ai_tidy_keeps_numbers_and_sets_category(admin, tafe, fake_anthropic):
    fake, _ = fake_anthropic
    fake.mode = "ok"
    d = _complaint(admin, "6000320005")
    fake.reply = json.dumps({"description": "Thread damage on M5.", "category": "Thread"})
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.tafe_complaints import ai_process, part_vals, save_part_vals
    with SessionLocal() as db:
        c = db.get(Complaint, d["id"])
        v = part_vals(c, c.parts[0])
        v["_ai_pending"] = True
        save_part_vals(c, c.parts[0], v)
        ai_process(db, c, translate=False)
        db.commit()
        assert c.parts[0].description == "Thread damage on M5." and c.parts[0].defect_category == "Thread"
        # a reply that drops a number is refused: TAFE text is kept
        fake.reply = json.dumps({"description": "Thread damage.", "category": "Thread"})
        v = part_vals(c, c.parts[0])
        v["_ai_pending"] = True
        save_part_vals(c, c.parts[0], v)
        c.parts[0].description = "Thread damage M5"
        warnings = ai_process(db, c, translate=False)
        assert c.parts[0].description == "Thread damage M5" and warnings


def test_slots_and_cron_guard(admin, tafe, monkeypatch):
    from app.services.tafe_sync import IST, current_slot
    at = lambda h, m: datetime(2026, 12, 14, h, m, tzinfo=IST)
    assert current_slot(at(6, 59), "07:00,13:00") is None
    assert current_slot(at(7, 30), "07:00,13:00").hour == 7
    assert current_slot(at(13, 5), "07:00,13:00").hour == 13
    assert current_slot(at(18, 0), "07:00,13:00") is None
    r = admin.get("/api/cron/tafe-sync")
    assert r.status_code == 503   # no CRON_SECRET: refused
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    assert admin.get("/api/cron/tafe-sync", headers={"Authorization": "Bearer nope"}).status_code == 401
    r = admin.get("/api/cron/tafe-sync", headers={"Authorization": "Bearer s3cret-value"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_deleted_tafe_complaint_is_not_created_again(admin, tafe):
    d = _complaint(admin, "6000320012")
    assert admin.delete(f"/api/admin/complaints/{d['id']}", headers=H).status_code == 200
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H).json()
    assert run["status"] == "done" and run["stats"]["complaints_created"] == 0
    assert admin.get("/api/admin/complaints?q=6000320012", headers=H).json()["total"] == 0


def test_status_endpoint(admin, tafe):
    s = admin.get("/api/admin/sync/status", headers=H).json()
    assert s["configured"] and s["plants"] == ["1000", "1030"] and s["last_run"]
    assert "secret-pass" not in json.dumps(s)
    runs = admin.get("/api/admin/sync/runs", headers=H).json()
    assert len(runs) >= 4


# ---------------------------------------------------------------- Phase 2: history + analytics

def register_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Complaint Register"
    ws.append(["Customer Complaint Register"])
    ws.append([" REJECTION DATA - Complaint received by Tafe chennal/Email"])
    ws.append(["SI.\nNo", "Notification Number ", "Date", "Month", "Year", "Part Number", "Description", "Qty", "Plant ",
               "Detail of Non Conformance", "Defect Category", "Disposition Action", "Remarks"])
    ws.append([None] * 11 + ["Rejected"])
    rows = [
        (1, 6000253685, datetime.combine(TODAY - timedelta(days=90), datetime.min.time()), "1826A12301", "ASSY. PIPE", 1, "1030", "Pipe line adapter joint leak observed", "Leak"),
        (2, "006000253811", datetime.combine(TODAY - timedelta(days=60), datetime.min.time()), "1826A12301", "ASSY. PIPE", 2, "1030", "Brazing joint leakage", "Leakage"),
        (3, 6000253812, datetime.combine(TODAY - timedelta(days=40), datetime.min.time()), "1826A12301", "ASSY. PIPE", 1, "1030", "Cracks near flange weld", "Cracks"),
        (4, 6000254114, datetime(2026, 7, 5), "0716701M91", "Assy.pipe -pre filter", 200, "1030", "Nick mark on M14 face", "Damage"),
        (5, None, datetime(2026, 7, 9), "2316A06401", "ASSY SUCTION PIPE", 1, "1000", "Paint on thread", "CED Issue"),
    ]
    for r in rows:
        ws.append([r[0], r[1], r[2], "x", "2026", r[3], r[4], r[5], r[6], r[7], r[8], None, None])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_history_import_and_analytics(admin, tafe):
    files = {"file": ("register.xlsx", register_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    r = admin.post("/api/admin/history/import", files=files, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 5
    r = admin.post("/api/admin/history/import", files=files, headers=H)   # importing again updates, never duplicates
    assert r.json() == {"rows_in_file": 6, "created": 0, "updated": 5, "skipped": 1}
    a = admin.get("/api/admin/analytics", headers=H).json()
    cats = {p["category"]: p["count"] for p in a["pareto"]}
    assert cats["Leak"] >= 2 and cats["Paint / CED"] == 1 and cats["Crack"] == 1   # Leak + Leakage merged
    assert a["pareto"][-1]["cum_pct"] == 100.0
    assert a["totals"]["from_register"] == 5 and a["totals"]["from_tafe"] - tafe.before_analytics_tafe == 15
    top = {p["part_number"]: p for p in a["top_parts"]}
    assert top["1826A12301"]["count"] == 5          # 3 register + 2 TAFE (TIPS I + TIPS II)
    # repeat alert, in a window ending today (other test modules add complaints with later dates, which would move
    # the default window - it ends at the newest complaint - past this module's records)
    alerts = admin.get(f"/api/admin/analytics?date_to={TODAY.isoformat()}", headers=H).json()["repeat_alerts"]
    assert any(x["part_number"] == "1826A12301" for x in alerts)
    bad = admin.post("/api/admin/history/import", files={"file": ("x.xlsx", b"not excel", "application/octet-stream")}, headers=H)
    assert bad.status_code == 400


# ---------------------------------------------------------------- Phase 3: process documents

def pfd_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "PFD"
    ws.append(["PROCESS FLOW DIAGRAM"])
    ws.append(["Part Name", "ASSY. PIPE", None, "Customer", "TAFE"])
    ws.append(["Part No.", "1826A12301", None, "Drawing Rev & Date", "02"])
    ws.append(["Process No.", "Operation", "Description of Operation", "Machine", "Process Characteristics ( Input )", "Responsibility"])
    ws.append([80, None, "Gas Welding With Child Parts", "Gas Welding Machine", "Gas Pressure,Torch Flame", "Operator"])
    ws.append([90, None, "Tag & Full Run Weld", "Mig welding Machine", "Volt, ampere", "Operator"])
    ws.append([120, None, "Leak Testing", "Leak Testing Machine", "Blow Holes", "Inspector"])
    ws2 = wb.create_sheet("CP")
    ws2.append([" CONTROL PLAN"])
    ws2.append(["Part Number ", ": 1826A12301"])
    ws2.append(["Oper No", "Operation Description", "Machine,Device Jig,Tools For Mfg.", "Characteristics Description", None,
                "Product/Process Specification Tolerance", "Evaluation/ Measurement Technique", "Sample", None,
                "Control method", "Reaction plan & Corrective action"])
    ws2.append([None, None, None, "Product", "Process", None, None, "Size", "Frequency"])
    ws2.append(["90", "MIG welding", "CO2 Mig Welding Machine", "Welded Area", None, "Free from blow holes", "Visual",
                "2 Nos.", "1 Hr.", "PIR", "Correct the Process"])
    ws2.append([None, None, None, None, "Weld angle", "90 ± 2 deg", "Fixture", "5 nos.", "New setting", "Set-up approval", None])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_process_docs_upload(admin, tafe):
    files = {"file": ("pfd-cp.xlsx", pfd_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    r = admin.post("/api/admin/process-docs", files=files, headers=H)
    assert r.status_code == 201, r.text
    docs = r.json()
    assert {d["doc_type"] for d in docs} == {"pfd", "control_plan"}
    assert all(d["applies_to"] == "1826A12301" for d in docs)
    cp = admin.get(f"/api/admin/process-docs/{[d for d in docs if d['doc_type'] == 'control_plan'][0]['id']}", headers=H).json()
    assert any("Weld angle" in row["text"] and row.get("op") == "90" for row in cp["rows"])   # op carried down


def test_root_cause_suggestion_is_removed(admin, tafe):
    """The AI root-cause suggestion no longer exists: no routes, no service, no sync step."""
    import importlib.util
    d = _complaint(admin, "220013456")
    pid = d["parts"][0]["id"]
    assert admin.get(f"/api/admin/parts/{pid}/root-cause", headers=H).status_code == 404
    assert admin.post(f"/api/admin/parts/{pid}/root-cause/generate", headers=H).status_code in (404, 405)
    assert admin.post("/api/admin/root-cause/1/accept", headers=H).status_code in (404, 405)
    assert importlib.util.find_spec("app.services.root_cause") is None
    from app.config import get_settings
    assert not hasattr(get_settings(), "tafe_auto_root_cause")


def test_repeat_warning_and_tips2_description(admin, tafe):
    # TIPS II details now open the way the live portal does (hiddenCommand + keyid, 303 redirect)
    d = _complaint(admin, "220013456")
    assert _part(d, "220013456")["description"] == "Pitch distance oversize"
    # part 1826A12301: 3 register rows (40-90 days ago) are EARLIER complaints (TIPS I 6000310814 is counted in
    # this same complaint, so it is not an earlier one)
    assert d["repeat"]["count_6m"] >= 3 and "Leak" in d["repeat"]["categories"]
    feed = admin.get("/api/public/display").json()
    assert all("repeat" in x for x in (feed.get("complaints") or feed.get("items") or []))


def test_sync_makes_no_root_cause_ai_call(admin, tafe, fake_anthropic, monkeypatch):
    """With TAFE AI on, a sync still never asks Claude for a root cause (that feature was removed)."""
    from app.config import get_settings
    fake, _ = fake_anthropic
    fake.mode, fake.requests[:] = "ok", []
    monkeypatch.setattr(get_settings(), "tafe_auto_ai", True)
    # one new notification on a date no other test uses, so only it is in this sync's scope
    row = {"no": "6000390001", "type": "A1", "date": "01/12/2027", "part": "1826A12301", "desc": "ASSY. PIPE", "qty": 1,
           "lot": "", "plant": "1030", "rtype": "Assembly Rejection", "status": "", "defects": ["Weld leak at nut end"]}
    tafe.tips1.append(row)
    try:
        run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": "2027-12-01",
                                                        "date_to": "2027-12-01"}, headers=H).json()
    finally:
        tafe.tips1.remove(row)
    assert run["status"] == "done" and run["stats"]["complaints_created"] == 1
    assert any(s["kind"] == "ai" for s in run["steps"])           # the AI step ran ...
    assert not any("root cause" in str(r["body"]).lower() or "root-cause" in str(r["body"]).lower() for r in fake.requests)
    assert not any("root-cause" in line or "root cause" in line for line in run["log"])


def test_missing_tafe_text_is_retried_and_estimated(admin, tafe, fake_anthropic):
    import json as _json
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.description_estimate import estimate_for_complaint, needs_estimate
    st = tafe
    st.tips1.append({"no": "6000399999", "type": "A1", "date": ddmm(3), "part": "1826A12301", "desc": "ASSY. PIPE",
                     "qty": 4, "lot": "", "plant": "1030", "rtype": "Assembly Rejection", "status": "", "defects": []})
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H).json()
    assert any("no defect text" in line for line in run["log"])
    d = _complaint(admin, "6000399999")
    assert _part(d, "6000399999")["description"].startswith("[Waiting")   # a third defect of the part's complaint
    # AI writes the probable defect from the part's history, and Hindi / Tamil at the same time
    fake, _ = fake_anthropic
    fake.mode = "ok"
    fake.by_language = {"ta": "குழாய் இணைப்பில் கசிவு இருக்கலாம். பிரேசிங் இணைப்பை சரிபார்க்கவும் தயவு செய்து.",
                        "hi": "पाइप जोड़ पर रिसाव हो सकता है। कृपया ब्रेज़िंग जोड़ की जाँच करें, धन्यवाद।"}
    fake.reply = _json.dumps({"description": "Leak at the brazed pipe joint", "category": "Leak",
                              "confidence": "medium", "reason": "3 of 4 earlier complaints were leaks"})
    s = get_settings()
    old = s.auto_translate, s.auto_approve_translations
    s.auto_translate = s.auto_approve_translations = True
    from .test_auto_translate import set_mode
    set_mode("auto_approve")       # this test checks automatic approval (mode B; the default is A)
    try:
        with SessionLocal() as db:
            c = db.get(Complaint, d["id"])
            assert needs_estimate(c)
            estimate_for_complaint(db, c)
            db.commit()
        prompt = [r for r in fake.requests if "EARLIER COMPLAINTS" in str(r["body"])][-1]["body"]["messages"][0]["content"]
        assert "Pipe line adapter joint leak observed" in prompt   # the register history was used
        d = _complaint(admin, "6000399999")
        p = _part(d, "6000399999")
        assert p["description"] == "Probable defect: Leak at the brazed pipe joint." and p["defect_category"] == "Leak"
        assert p["translation_state"] == "approved" and p["hindi_translation_state"] == "approved"
        issue = _issue(d, "6000399999")
        assert issue["description_estimated"] and issue["estimate"]["confidence"] == "medium"
        # TAFE's real text arrives later: it replaces the estimate
        st.tips1[-1]["defects"] = ["Brazing joint leak at nut end"]
        admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 30}, headers=H)
        d = _complaint(admin, "6000399999")
        assert _part(d, "6000399999")["description"] == "Brazing joint leak at nut end"
        assert not _issue(d, "6000399999")["description_estimated"]
    finally:
        s.auto_translate, s.auto_approve_translations = old
        set_mode(None)
        fake.by_language = None


def test_description_fits_two_tv_lines_and_invented_numbers_are_dropped(admin, tafe, fake_anthropic):
    fake, _ = fake_anthropic
    fake.mode = "ok"
    d = _complaint(admin, "6000320005")
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.ai_assist import TV_CHARS, two_lines
    from app.services.tafe_complaints import DESC_VERSION, ai_process, needs_upgrade, part_vals, save_part_vals
    with SessionLocal() as db:
        c = db.get(Complaint, d["id"])
        part = c.parts[0]
        v = part_vals(c, part)
        original = v["part.description"]
        nums = __import__("re").findall(r"\d+", original)
        fake.reply = json.dumps({"defect": original, "category": "Thread", "impact": "The nut cannot be fitted"})
        v["_ai_pending"] = True
        save_part_vals(c, part, v)
        ai_process(db, c, translate=False)
        db.commit()
        text = c.parts[0].description
        assert text.endswith("The nut cannot be fitted.") and all(n in text for n in nums) and len(text) <= TV_CHARS
        assert part_vals(c, part)["_desc_v"] == DESC_VERSION and not needs_upgrade(c)
        # an explanation with a number TAFE never gave is left out; the defect sentence is still used
        fake.reply = json.dumps({"defect": original, "category": "Thread", "impact": "Torque was 987654 Nm."})
        v = part_vals(c, part)
        v["_ai_pending"] = True
        save_part_vals(c, part, v)
        warnings = ai_process(db, c, translate=False)
        assert "987654" not in c.parts[0].description and any("987654" in w for w in warnings)
        # descriptions from older prompts are rewritten on the next sync
        v = part_vals(c, part)
        v["_desc_v"] = 2
        save_part_vals(c, part, v)
        assert needs_upgrade(c)
    # notes about missing data never reach the TV, and the text stays within 2 lines
    assert two_lines("Probable defect: Leak at the brazed joint",
                     "There are no earlier complaints on record. Oil leaks on the tractor.") == \
        "Probable defect: Leak at the brazed joint. Oil leaks on the tractor."
    assert two_lines("Thread damage on M5", "x" * 300) == "Thread damage on M5."


def test_ai_cannot_change_or_add_numbers(monkeypatch):
    """15 pcs must not become 115 pcs on the TV; a number TAFE never gave must not appear."""
    import app.services.ai_assist as a
    monkeypatch.setattr(a, "ai_status", lambda: {"available": True})
    monkeypatch.setattr(a, "create_message", lambda *x, **k: None)

    def run(orig, reply):
        monkeypatch.setattr(a, "reply_text", lambda resp: json.dumps(reply))
        r = a.tidy_defect(orig)
        return r.description, r.used_ai

    assert run("15 pcs leak", {"defect": "115 pcs leak", "category": "Leak"}) == ("15 pcs leak", False)
    assert run("part 6000309099 bend", {"defect": "Part 60003090990 bend"})[1] is False
    assert run("leak at joint", {"defect": "Leak at joint, 3 pcs"})[1] is False
    assert run("thread M10x1.25 damage", {"defect": "Thread M10x1.25 is damaged"}) == ("Thread M10x1.25 is damaged.", True)
    # a real sentence about the part is kept even when it uses a word like "pattern"
    assert a.two_lines("Leak at joint", "The thread pattern is damaged.") == "Leak at joint. The thread pattern is damaged."
    assert a.two_lines("", "Oil leaks.") == "Oil leaks."
