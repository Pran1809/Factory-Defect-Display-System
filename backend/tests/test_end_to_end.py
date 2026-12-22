"""Phase 4 (16/12/2026): the complete workflow, end to end, with the FAKE TAFE portal and the fake Anthropic API:

  TAFE TIPS I / II notifications -> plant / date / number checks -> details -> duplicate check -> draft complaint
  (whatever the notification's age) -> Hindi -> Tamil -> validation -> automatic approval -> admin review and edits
  -> publish -> Worker TV and user dashboard (one public feed) -> unpublish -> analytics and sync history.

Everything runs in the pytest database only. Notification numbers 7319xxxxxx (checked: used by no other test) and dates about 1000 days ago are used
by no other test, so no other test's sync touches these complaints."""
import json
import os
from datetime import date, timedelta

import pytest

from . import fake_tafe
from .conftest import H, add_media, image_bytes
from .test_auto_translate import set_mode
from .test_translation_workflow import DESC, HI, TA, calls
from .test_translation_workflow import ai  # noqa: F401,F811  (the fake Anthropic fixture)

OLD_DAY = date.today() - timedelta(days=1000)      # about 2.7 years old: must still become a draft complaint
HI_EDIT = HI + " (जाँचा गया)"                        # a person's Hindi: keeps every number


def dm(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def tafe_row(no, day, plant, part, level="I", defect=DESC, qty=3):
    return {"no": no, "type": "A1" if level == "I" else "N7", "date": dm(day), "part": part, "desc": "PIPE ASSY",
            "qty": qty, "lot": "", "plant": plant, "rtype": "Assembly Rejection", "status": "",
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
    yield st
    st.tips1, st.tips2, st.tips1_empty, st.duplicate_first = [], [], False, False
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()


@pytest.fixture
def e2e(admin, ai, tafe):  # noqa: F811
    set_mode(None)                      # the default: generate AND approve automatically after validation
    tafe.tips1, tafe.tips2, tafe.tips1_empty, tafe.duplicate_first = [], [], False, False
    yield ai, tafe
    tafe.tips1, tafe.tips2, tafe.tips1_empty, tafe.duplicate_first = [], [], False, False


def sync(admin, day):
    r = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True,
                                                  "date_from": day.isoformat(), "date_to": day.isoformat()}, headers=H)
    assert r.status_code == 200, r.text
    run = r.json()
    s = run["stats"]   # the run's figures always add up
    assert s["listed"] == s["new_notifications"] + s["existing_notifications"]
    assert s["complaints_considered"] == (s["complaints_created"] + s["complaints_updated"] + s["complaints_unchanged"]
                                          + s["complaints_skipped"] + s["complaints_failed"])
    return run


def complaint_of(admin, no):
    items = admin.get(f"/api/admin/complaints?status=all&q={no}", headers=H).json()["items"]
    mine = [c for c in items if no in c.get("notification_nos", [])]
    assert len(mine) == 1, f"{no}: {len(mine)} complaints"   # never a duplicate (counted in exactly one complaint)
    return admin.get(f"/api/admin/complaints/{mine[0]['id']}", headers=H).json()


def public(admin):
    """The Worker TV and the user dashboard read the same public feed (no sign-in)."""
    return admin.get("/api/public/display").json()["complaints"]


def on_tv(admin, cid):
    return next((c for c in public(admin) if c["id"] == cid), None)


def status(d, lang, i=0):
    return d["parts"][i]["hindi_status" if lang == "hi" else "tamil_status"]["status"]


# ---------------------------------------------------------------- the whole workflow

def test_complete_workflow_from_tafe_to_the_worker_tv(admin, e2e):
    ai, tafe = e2e
    # 1. TAFE: TIPS I (plant 1000) and TIPS II (plant 1030), both about 1000 days old
    tafe.tips1 = [tafe_row("7319000001", OLD_DAY, "1000", "2916A01401")]
    tafe.tips2 = [tafe_row("7319000002", OLD_DAY, "1030", "3517B02201", level="II", qty=4)]
    ai.requests.clear()
    run = sync(admin, OLD_DAY)
    s = run["stats"]
    assert run["status"] == "done" and run["detailed"], run.get("error")
    assert (s["listed"], s["new_notifications"], s["existing_notifications"], s["duplicates"]) == (2, 2, 0, 0)
    assert (s["complaints_created"], s["complaints_skipped"], s["complaints_failed"]) == (2, 0, 0)

    # 2. the complaints: drafts, with TAFE's number, plant, date, part number, quantity and defect text
    a, b = complaint_of(admin, "7319000001"), complaint_of(admin, "7319000002")
    for c, plant, pn, level, qty in ((a, "1000", "2916A01401", "I", 3), (b, "1030", "3517B02201", "II", 4)):
        assert c["status"] == "draft" and c["source"] == "tafe" and c["tafe"]["tips_level"] == level
        assert c["plant"].endswith(plant) and c["inspection_date"] == OLD_DAY.isoformat()
        p = c["parts"][0]
        assert (p["part_number"], p["description"], p["quantity_rejected"]) == (pn, DESC, qty)

    # 3. Hindi and Tamil: written automatically, checked, approved automatically (every number, code and unit kept)
    for c in (a, b):
        p = c["parts"][0]
        assert status(c, "hi") == "approved" and status(c, "ta") == "approved"
        assert p["hindi_translation"]["hindi_text"] == HI and p["translation"]["tamil_text"] == TA
        assert p["hindi_translation"]["auto_approved"] and p["translation"]["auto_approved"]
        for keep in ("2916A01401", "50.25", "50.00", "0.10", "mm", "20", "3"):
            assert keep in HI and keep in TA
    assert len(calls(ai)) == 4                       # one call per language per complaint, nothing repeated

    # 4. drafts are never on the Worker TV / user dashboard
    assert on_tv(admin, a["id"]) is None and on_tv(admin, b["id"]) is None

    # 5. admin review: edit the English and the Hindi; a person's Hindi is kept, the AI's Tamil is written again
    pid = a["parts"][0]["id"]
    r = admin.put(f"/api/admin/parts/{pid}/hindi", json={"hindi_text": HI_EDIT}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["hindi_translation"]["hindi_text"] == HI_EDIT
    admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    ai.requests.clear()
    r = admin.put(f"/api/admin/parts/{pid}", json={"description": DESC + " Seen at assembly."}, headers=H)
    assert r.status_code == 200
    a = admin.get(f"/api/admin/complaints/{a['id']}", headers=H).json()
    p = a["parts"][0]
    assert p["description"].endswith("Seen at assembly.")
    assert p["hindi_translation"]["hindi_text"] == HI_EDIT and status(a, "hi") == "needs_review"   # never overwritten
    assert status(a, "ta") == "approved" and p["translation"]["tamil_text"] == TA                 # AI text: rewritten
    assert [("Tamil" in str(c["body"]["system"])) for c in calls(ai)] == [True]
    # approving the old Hindi as it is, against the new English, is refused; the editor's Approve button sends the
    # text it shows, which saves it for the new English and approves it (what ExplanationPanel does)
    stale = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    assert stale.status_code == 409 and stale.json()["code"] == "stale"
    ok = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={"hindi_text": HI_EDIT}, headers=H)
    assert ok.status_code == 200 and ok.json()["parts"][0]["hindi_status"]["status"] == "approved"

    # 6. photo, publish -> on the TV / dashboard with everything the workers need
    up = add_media(admin, a["id"], [("weld.jpg", image_bytes(), "image/jpeg")], part_id=pid)
    assert up.status_code == 201, up.text
    assert admin.post(f"/api/admin/complaints/{a['id']}/publish", headers=H).status_code == 200
    shown = on_tv(admin, a["id"])
    assert shown and shown["notification_no"] == "7319000001" and shown["tips_level"] == "I"
    assert shown["notification_type_label"] and "A1" in shown["notification_type_label"]
    sp = shown["parts"][0]
    assert (sp["part_number"], sp["quantity_rejected"]) == ("2916A01401", 3)
    assert sp["description"].endswith("Seen at assembly.")
    assert sp["hindi_text"] == HI_EDIT and sp["tamil_text"] == TA and len(sp["media"]) == 1
    assert on_tv(admin, b["id"]) is None                                    # B is still a draft
    media = sp["media"][0]
    assert admin.get(media["url"]).status_code == 200                       # the image itself loads

    # 7. a repeated sync of the same dates: nothing duplicated, nothing translated again, the admin's text kept
    ai.requests.clear()
    again = sync(admin, OLD_DAY)
    s2 = again["stats"]
    assert (s2["new_notifications"], s2["existing_notifications"]) == (0, 2)
    assert (s2["complaints_created"], s2["complaints_updated"], s2["complaints_unchanged"]) == (0, 0, 2)
    assert not calls(ai)
    assert complaint_of(admin, "7319000001")["parts"][0]["description"].endswith("Seen at assembly.")

    # 8. TAFE changes B's quantity -> B is updated (still one complaint), A is unchanged
    tafe.tips2 = [tafe_row("7319000002", OLD_DAY, "1030", "3517B02201", level="II", qty=6)]
    upd = sync(admin, OLD_DAY)["stats"]
    assert (upd["complaints_created"], upd["complaints_updated"], upd["complaints_unchanged"]) == (0, 1, 1)
    assert complaint_of(admin, "7319000002")["parts"][0]["quantity_rejected"] == 6

    # 9. unpublish -> off the TV and the dashboard
    assert admin.post(f"/api/admin/complaints/{a['id']}/unpublish", headers=H).status_code == 200
    assert on_tv(admin, a["id"]) is None

    # 10. analytics and history count each notification once
    an = admin.get("/api/admin/analytics", params={"date_from": OLD_DAY.isoformat(), "date_to": OLD_DAY.isoformat()},
                   headers=H).json()
    assert an["totals"]["complaints"] == 2 and an["totals"]["from_tafe"] == 2 and an["totals"]["qty"] == 3 + 6
    assert {p["part_number"] for p in an["top_parts"]} == {"2916A01401", "3517B02201"}
    assert {x["plant"] for x in an["by_plant"]} == {"1000", "1030"}
    runs = admin.get("/api/admin/sync/runs", headers=H).json()
    mine = [x for x in runs if x["date_from"] == OLD_DAY.isoformat()]
    assert [x["stats"]["complaints_created"] for x in mine][:3] == [0, 0, 2]     # newest first; created once
    hist = admin.get(f"/api/admin/complaints/{a['id']}/history", headers=H).json()
    actions = [e["action"] for e in hist]
    assert {"created_from_tafe", "published", "unpublished"} <= set(actions)


# ---------------------------------------------------------------- failure paths

def test_ai_failure_never_blocks_a_tafe_complaint_and_the_tv_stays_safe(admin, e2e):
    ai, tafe = e2e
    day = OLD_DAY - timedelta(days=1)
    tafe.tips1 = [tafe_row("7319000101", day, "1000", "2916A01411")]   # its own part: a new complaint
    ai.mode = "rate_limit"
    run = sync(admin, day)
    assert run["status"] == "done" and run["stats"]["complaints_created"] == 1
    c = complaint_of(admin, "7319000101")
    assert c["status"] == "draft" and status(c, "hi") == "failed" and status(c, "ta") == "failed"
    # published without translations: the TV shows the English only (nothing half-written)
    assert admin.post(f"/api/admin/complaints/{c['id']}/publish", headers=H).status_code == 200
    p = on_tv(admin, c["id"])["parts"][0]
    assert p["description"] == DESC and p["hindi_text"] == "" and p["tamil_text"] == ""
    # Settings -> Retry failed translations, once the AI works again
    ai.mode = "ok"
    r = admin.post("/api/admin/translations/retry-failed", headers=H).json()
    assert r["succeeded"] >= 2
    c = admin.get(f"/api/admin/complaints/{c['id']}", headers=H).json()
    assert status(c, "hi") == "approved" and status(c, "ta") == "approved"
    p = on_tv(admin, c["id"])["parts"][0]
    assert p["hindi_text"] == HI and p["tamil_text"] == TA
    admin.post(f"/api/admin/complaints/{c['id']}/unpublish", headers=H)


def test_retry_after_empty_details_creates_each_complaint_once(admin, e2e):
    ai, tafe = e2e
    day = OLD_DAY - timedelta(days=2)
    # the same part and defect reported by both plants: ONE complaint, the defect counted twice
    tafe.tips1 = [tafe_row("7319000201", day, "1000", "2916A01421"), tafe_row("7319000202", day, "1030", "2916A01421")]
    tafe.duplicate_first = True                 # TAFE shows the first notification on two rows
    tafe.tips1_empty = True                     # and every "View Details" answers with an empty popup
    run = sync(admin, day)
    s = run["stats"]
    assert run["status"] in ("incomplete", "failed")
    assert (s["complaints_created"], s["complaints_skipped"], s["skipped_reasons"]) == (0, 2, {"no_details": 2})
    assert s["duplicates"] == 2                 # one extra row in each plant's TIPS I list
    tafe.tips1_empty = False
    again = admin.post(f"/api/admin/sync/runs/{run['id']}/continue", headers=H).json()
    s2 = again["stats"]
    assert again["status"] == "done", again.get("error")
    assert (s2["listed"], s2["duplicates"], s2["complaints_considered"], s2["complaints_created"],
            s2["complaints_skipped"]) == (2, 2, 2, 2, 0)                    # not inflated by the retry
    one, two = complaint_of(admin, "7319000201"), complaint_of(admin, "7319000202")   # counted once each ...
    assert one["id"] == two["id"] and len(one["parts"]) == 1                          # ... in the same defect
    p = one["parts"][0]
    assert p["occurrences"] == 2 and p["quantity_rejected"] == 6                     # 3 + 3, cumulated
    assert one["status"] == "draft" and status(one, "hi") == "approved" and status(one, "ta") == "approved"
    assert json.dumps(s2).count("history_only") == 0
