"""Hindi / Tamil workflow: modes A/B/C, statuses, approval, edits, English changes, protection of a person's text,
AI failures and retries, exact numbers / codes / units, the Worker TV and TAFE imports."""
from datetime import date

import pytest

from .conftest import H
from .test_auto_translate import set_mode
from .test_sync_schedule import row, tafe  # noqa: F401  (the fake TAFE fixture)

DESC = "Pipe OD 50.25 mm against 50.00 +/- 0.10 mm on part 2916A01401. 3 of 20 rejected."
HI = "पाइप 2916A01401 का बाहरी व्यास 50.25 mm है, सीमा 50.00 +/- 0.10 mm है। 20 में से 3 अस्वीकृत।"
TA = "குழாய் 2916A01401 வெளிப்புற விட்டம் 50.25 mm; அனுமதி 50.00 +/- 0.10 mm. 20 இல் 3 நிராகரிக்கப்பட்டது."
HI_BAD = "पाइप का व्यास बड़ा है, सीमा से बाहर है। कुछ पुर्जे अस्वीकृत हुए, कृपया जाँच करें।"   # numbers, code, unit lost
TA_EDIT = "குழாய் 2916A01401 விட்டம் 50.25 mm, அனுமதி 50.00 +/- 0.10 mm. 20 இல் 3 நிராகரிப்பு (திருத்தியது)."


@pytest.fixture
def ai(fake_anthropic, monkeypatch):
    from app.config import get_settings
    fake, _ = fake_anthropic
    fake.mode, fake.by_language = "ok", {"hi": HI, "ta": TA}
    fake.requests.clear()
    s = get_settings()
    monkeypatch.setattr(s, "auto_translate", True)
    monkeypatch.setattr(s, "auto_approve_translations", True)
    set_mode("auto_manual")              # most tests below check mode A; the default (B) has its own tests
    yield fake
    set_mode(None)
    fake.mode, fake.by_language = "ok", None


def create(admin, desc=DESC, pn="2916A01401", qty=3):
    r = admin.post("/api/admin/complaints", json={
        "complaint_type": "single", "plant": "Madurai K Patti - 1000", "quantity_supplied": 20,
        "parts": [{"part_number": pn, "description": desc, "quantity_rejected": qty}]}, headers=H)
    assert r.status_code in (200, 201), r.text
    return r.json()


def st(d, lang):
    return d["parts"][0]["hindi_status" if lang == "hi" else "tamil_status"]


def calls(fake):
    return [r for r in fake.requests if "Translate an English customer complaint" in str(r["body"].get("system"))]


def tv(admin, cid):
    feed = admin.get("/api/public/display").json()["complaints"]
    return next((c for c in feed if c["id"] == cid), None)


# ---------------------------------------------------------------- mode, generation, approval

def test_default_mode_generates_and_approves_automatically_after_validation(admin, ai):
    set_mode(None)                                            # nothing stored: the default applies
    m = admin.get("/api/admin/settings/translation", headers=H).json()
    assert m["mode"] == "auto_approve" and m["auto_generate"] and m["auto_approve"] and len(m["modes"]) == 3
    d = create(admin)
    p = d["parts"][0]
    assert st(d, "hi")["status"] == "approved" and st(d, "ta")["status"] == "approved"
    assert p["hindi_translation"]["auto_approved"] and p["translation"]["auto_approved"]
    assert len(calls(ai)) == 2                                # one call per language, no duplicates
    hist = admin.get(f"/api/admin/parts/{p['id']}/translations/history", headers=H).json()
    acts = [e["action"] for e in hist["events"]]
    assert {"hindi_generated", "tamil_generated", "hindi_auto_approved", "tamil_auto_approved"} <= set(acts)
    assert all(e["by"] == "automatic" for e in hist["events"] if e["action"].endswith("auto_approved"))
    assert p["description"] == DESC                           # the English is kept exactly
    # a translation that fails a check is NOT approved, and the history says why
    ai.by_language = {"hi": HI_BAD, "ta": TA}
    d = create(admin)
    assert st(d, "hi")["status"] == "needs_review" and st(d, "ta")["status"] == "approved"
    hist = admin.get(f"/api/admin/parts/{d['parts'][0]['id']}/translations/history", headers=H).json()
    assert any(e["action"] == "hindi_needs_review" and "50.25" in e["note"] for e in hist["events"])


def test_default_mode_failure_is_never_approved(admin, ai):
    set_mode(None)
    ai.mode = "rate_limit"
    d = create(admin)
    assert st(d, "hi")["status"] == "failed" and not d["parts"][0]["hindi_translation"]
    hist = admin.get(f"/api/admin/parts/{d['parts'][0]['id']}/translations/history", headers=H).json()
    assert any(e["action"] == "hindi_failed" for e in hist["events"])
    assert admin.get("/api/admin/complaints/" + str(d["id"]), headers=H).status_code == 200   # complaint saved


def test_mode_a_generates_without_approving(admin, ai):
    d = create(admin)
    assert st(d, "hi")["status"] == "generated" and st(d, "ta")["status"] == "generated"
    assert not d["parts"][0]["hindi_translation"]["is_approved"] and not d["parts"][0]["translation"]["is_approved"]
    sent = calls(ai)
    assert len(sent) == 2                                        # one Hindi, one Tamil
    msg = sent[0]["body"]["messages"][0]["content"]
    assert "2916A01401" in msg and "50.00 +/- 0.10 mm" in msg and "Quantity rejected: 3" in msg


def test_approve_hindi_and_tamil_individually_and_together(admin, ai):
    d = create(admin)
    pid = d["parts"][0]["id"]
    r = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H).json()
    assert st(r, "hi")["status"] == "approved" and st(r, "ta")["status"] == "generated"
    d2 = create(admin)
    pid2 = d2["parts"][0]["id"]
    r = admin.post(f"/api/admin/parts/{pid2}/translations/approve", json={}, headers=H).json()
    assert st(r, "hi")["status"] == "approved" and st(r, "ta")["status"] == "approved"


def test_automatic_approval_only_when_every_check_passes(admin, ai):
    assert admin.put("/api/admin/settings/translation", json={"mode": "auto_approve"}, headers=H).json()["mode"] == "auto_approve"
    d = create(admin)
    assert st(d, "hi")["status"] == "approved" and st(d, "ta")["status"] == "approved"
    ai.by_language = {"hi": HI_BAD, "ta": TA}
    d = create(admin)
    hi = st(d, "hi")
    assert hi["status"] == "needs_review" and not d["parts"][0]["hindi_translation"]["is_approved"]
    assert st(d, "ta")["status"] == "approved"
    assert any("50.25" in p for p in hi["problems"]) and any("2916A01401" in p for p in hi["problems"])
    assert any("mm" in p for p in hi["problems"]) and any("+/-" in p for p in hi["problems"])


def test_manual_only_mode_makes_no_ai_call(admin, ai):
    admin.put("/api/admin/settings/translation", json={"mode": "manual"}, headers=H)
    d = create(admin)
    assert st(d, "hi")["status"] == "pending" and st(d, "ta")["status"] == "pending" and not calls(ai)
    assert admin.put("/api/admin/settings/translation", json={"mode": "everything"}, headers=H).status_code == 422


# ---------------------------------------------------------------- editing, English changes, protection

def test_manual_edit_is_kept_and_needs_approval(admin, ai):
    d = create(admin)
    pid = d["parts"][0]["id"]
    r = admin.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": TA_EDIT}, headers=H).json()
    p = r["parts"][0]
    assert p["translation"]["tamil_text"] == TA_EDIT and p["translation"]["source"] == "ai_edited"
    assert st(r, "ta")["status"] == "generated" and st(r, "ta")["protected"] and not p["translation"]["is_approved"]


def test_english_change_regenerates_ai_text_but_never_a_persons_edit(admin, ai):
    d = create(admin)
    pid = d["parts"][0]["id"]
    admin.post(f"/api/admin/parts/{pid}/translations/approve", json={}, headers=H)
    admin.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": TA_EDIT}, headers=H)   # a person's Tamil
    before = admin.get(f"/api/admin/complaints/{d['id']}", headers=H).json()["parts"][0]
    ai.requests.clear()
    r = admin.put(f"/api/admin/parts/{pid}", json={"description": DESC + " Seen at assembly."}, headers=H).json()
    p = r["parts"][0]
    assert [("Hindi" in str(c["body"]["system"])) for c in calls(ai)] == [True]       # only Hindi was rewritten
    assert p["hindi_translation"]["id"] != before["hindi_translation"]["id"] and st(r, "hi")["status"] == "generated"
    assert p["translation"]["id"] == before["translation"]["id"] and p["translation"]["tamil_text"] == TA_EDIT
    assert st(r, "ta")["status"] == "needs_review"
    # replacing the person's text needs confirmation
    no = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
    assert no.status_code == 409 and no.json()["code"] == "confirm_replace"
    yes = admin.post(f"/api/admin/parts/{pid}/translation/generate?confirm_replace=true", headers=H).json()
    assert yes["parts"][0]["translation"]["tamil_text"] == TA and yes["parts"][0]["translation"]["source"] == "ai"
    hist = admin.get(f"/api/admin/parts/{pid}/translations/history", headers=H).json()
    tamil = [v for v in hist["versions"] if v["lang"] == "ta"]
    assert any(v["text"] == TA_EDIT and v["source"] == "ai_edited" and v["created_by"] == "admin" for v in tamil)
    assert any(v["approved"] is False and v["revoked_at"] for v in hist["versions"])        # approval withdrawn
    assert {"hindi_generated", "tamil_edited", "tamil_approved"} <= {e["action"] for e in hist["events"]}
    assert hist["original_english"].endswith("Seen at assembly.")


def test_regenerate_both_asks_before_replacing_and_reports_each_language(admin, ai):
    d = create(admin)
    pid = d["parts"][0]["id"]
    admin.put(f"/api/admin/parts/{pid}/hindi", json={"hindi_text": HI + " (जाँचा)"}, headers=H)
    r = admin.post(f"/api/admin/parts/{pid}/translations/generate", json={"langs": ["hi", "ta"]}, headers=H)
    assert r.status_code == 409 and r.json()["langs"] == ["hi"]
    ai.requests.clear()
    r = admin.post(f"/api/admin/parts/{pid}/translations/generate", json={"langs": ["hi", "ta"], "confirm_replace": True},
                   headers=H).json()
    assert r["results"]["hi"]["ok"] and r["results"]["ta"]["ok"] and len(calls(ai)) == 2


# ---------------------------------------------------------------- failures and retries

def test_ai_failure_is_recorded_does_not_block_and_can_be_retried(admin, ai):
    ai.mode = "rate_limit"
    d = create(admin)                                         # the complaint is saved anyway
    hi = st(d, "hi")
    assert hi["status"] == "failed" and "rate limit" in hi["error"]["message"].lower() and hi["error"]["retryable"]
    ai.mode = "ok"
    r = admin.post("/api/admin/translations/retry-failed", headers=H).json()
    assert r["succeeded"] >= 2
    d = admin.get(f"/api/admin/complaints/{d['id']}", headers=H).json()
    assert st(d, "hi")["status"] == "generated" and st(d, "ta")["status"] == "generated" and not st(d, "hi")["error"]


def test_automatic_attempts_stop_after_three_failures_for_the_same_english(admin, ai):
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.auto_translate import auto_translate
    ai.mode = "overloaded"
    d = create(admin)                                         # attempt 1
    for _ in range(4):
        with SessionLocal() as db:
            auto_translate(db, db.get(Complaint, d["id"]))
            db.commit()
    with SessionLocal() as db:
        c = db.get(Complaint, d["id"])
        import json
        assert json.loads(c.parts[0].translation_errors)["hi"]["attempts"] == 3
    ai.requests.clear()
    with SessionLocal() as db:
        auto_translate(db, db.get(Complaint, d["id"]))
    assert not calls(ai)                                      # no more automatic calls; Retry still works
    ai.mode = "ok"
    pid = d["parts"][0]["id"]
    assert admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H).status_code == 200


def test_explicit_generate_failure_is_shown_as_failed(admin, ai):
    admin.put("/api/admin/settings/translation", json={"mode": "manual"}, headers=H)
    d = create(admin)
    ai.mode = "rate_limit"
    pid = d["parts"][0]["id"]
    r = admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
    assert r.status_code == 429 and r.json()["retryable"]
    d = admin.get(f"/api/admin/complaints/{d['id']}", headers=H).json()
    assert st(d, "hi")["status"] == "failed"


# ---------------------------------------------------------------- exact values

def test_validation_keeps_numbers_codes_units_and_identifiers():
    from types import SimpleNamespace
    from app.services.auto_translate import validate
    c = SimpleNamespace(part_number=None, notification_no="6000310869")
    part = SimpleNamespace(description="Notification 6000310869: 3 pcs of 2916A01401 at 12.5 mm vs 12.0 ±0.2 mm. "
                                       "Inspect lot B04 before 02/12/2026.", part_number="2916A01401")
    good = ("अधिसूचना 6000310869: 2916A01401 के 3 पीस 12.5 mm, सीमा 12.0 ±0.2 mm। लॉट B04 की जाँच 02/12/2026 से पहले करें।")
    assert validate(c, part, "hi", good) == []
    bad = validate(c, part, "hi", "अधिसूचना: कुछ पुर्जों का माप गलत है, सीमा से बाहर है। लॉट की जाँच जल्द करें, धन्यवाद।")
    text = " ".join(bad)
    for must in ("6000310869", "2916A01401", "12.5", "0.2", "B04", "2026", "mm", "tolerance"):
        assert must in text, must


def test_tafe_codes_and_glued_words_are_checked_sensibly():
    """Seen on 21/12/2026: false or doubled review warnings and a good short Tamil text rejected."""
    from types import SimpleNamespace as NS
    from app.services.auto_translate import validate
    from app.services.translator import TAMIL_CHARS, looks_like, unglue
    c = NS(part_number=None, notification_no=None)
    # words TAFE wrote without spaces are not a code that must be copied letter for letter
    store = NS(description="Store Notification NO: 27000031994ESBR/24537 21NOSRECDINBAREMETALCOND", part_number=None)
    ok = "Store Notification NO: 27000031994ESBR/24537 के अनुसार 21 NOS bare metal condition में मिले। जाँच करें।"
    assert validate(c, store, "hi", ok) == []
    # a missing code is one problem, not "the number 01 is missing" as well
    b01 = NS(description="B01 Pipe bracket welding taper noticed", part_number=None)
    assert validate(c, b01, "hi", "पाइप ब्रैकेट की वेल्डिंग में टेपर (taper) पाया गया है।") == ["the code B01 is missing"]
    assert validate(c, b01, "hi", "B01 पाइप ब्रैकेट की वेल्डिंग में टेपर (taper) पाया गया है।") == []
    # a code stuck to the next word is still a code
    assert unglue("B05Seat rail mtg stud welding direction wrong") == "B05 Seat rail mtg stud welding direction wrong"
    b05 = NS(description="B05Seat rail mtg stud welding direction wrong", part_number=None)
    assert validate(c, b05, "hi", "Seat rail mtg stud की वेल्डिंग की दिशा गलत है।") == ["the code B05 is missing"]
    assert validate(c, b05, "ta", "B05 Seat rail mtg stud-இல் welding செய்யப்பட்ட திசை தவறாக உள்ளது.") == []
    # a short Tamil text that keeps English part names is real Tamil
    assert looks_like("Deflector-ன் MTG stud உடைந்துள்ளது.", TAMIL_CHARS)
    assert not looks_like("The deflector MTG stud is broken ஆம்", TAMIL_CHARS)


def test_codes_in_the_description_are_kept_by_the_prompt():
    from types import SimpleNamespace as NS
    from app.services.translator import PROMPTS, build_user_message
    for prompt in PROMPTS.values():
        assert "B01" in prompt and "copy each one exactly" in prompt and "customer requirement" not in prompt.lower()
    c = NS(plant="1000", customer_name=None, part_name=None, part_number=None, drawing_number=None,
           machine_number=None, material=None, batch_number=None, quantity_supplied=None)
    p = NS(part_number="X", quantity_rejected=1, defect_category=None, description="B05Seat rail stud bent")
    assert "B05 Seat rail stud bent" in build_user_message(c, p, "ta")


# ---------------------------------------------------------------- Worker TV

def test_worker_tv_shows_only_approved_translations(admin, ai):
    d = create(admin)
    cid, pid = d["id"], d["parts"][0]["id"]
    assert admin.post(f"/api/admin/complaints/{cid}/publish", headers=H).status_code == 200
    p = tv(admin, cid)["parts"][0]
    assert p["description"] == DESC and p["hindi_text"] == "" and p["tamil_text"] == ""     # generated, not approved
    admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    p = tv(admin, cid)["parts"][0]
    assert p["hindi_text"] == HI and p["tamil_text"] == ""
    ai.mode = "rate_limit"                                   # English edited, the new Hindi fails: nothing stale shown
    admin.put(f"/api/admin/parts/{pid}", json={"description": DESC + " Recheck."}, headers=H)
    p = tv(admin, cid)["parts"][0]
    assert p["hindi_text"] == "" and p["description"].endswith("Recheck.")


# ---------------------------------------------------------------- TAFE imports

def test_tafe_import_gets_translations_once_and_sync_does_not_repeat_them(admin, ai, tafe):  # noqa: F811
    day = date(2027, 11, 1)    # a date no other test uses: only this test's complaint is in the sync's range
    tafe.tips1, tafe.tips2 = [row("9500000001", day, "1000", "2916A01441", "Adaptor tight 12.5 mm")], []   # its own part
    body = {"confirmed": True, "date_from": day.isoformat(), "date_to": day.isoformat()}
    run = admin.post("/api/admin/sync/start", json=body, headers=H).json()
    assert run["status"] == "done" and any("Hindi and Tamil written for 1" in line for line in run["log"]), \
        [ln[16:] for ln in run["log"] if "AI" in ln or "complaints:" in ln or "finished" in ln][-4:]
    assert len(calls(ai)) == 2
    lst = admin.get("/api/admin/complaints?status=all&q=9500000001", headers=H).json()["items"]
    d = admin.get(f"/api/admin/complaints/{lst[0]['id']}", headers=H).json()
    assert d["status"] == "draft" and st(d, "hi")["status"] in ("generated", "needs_review")
    ai.requests.clear()
    run = admin.post("/api/admin/sync/start", json=body, headers=H).json()
    assert run["status"] == "done" and not calls(ai)          # unchanged English: no new Anthropic call


def test_tafe_import_is_not_blocked_by_ai_failure(admin, ai, tafe):  # noqa: F811
    day = date(2027, 11, 2)    # unique to this test
    tafe.tips1, tafe.tips2 = [row("9500000002", day, "1000", "2916A01431", "Adaptor tight")], []   # its own part
    ai.mode = "rate_limit"
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "date_from": day.isoformat(),
                                                    "date_to": day.isoformat()}, headers=H).json()
    assert run["status"] == "done" and run["stats"]["complaints_created"] == 1
    assert any("was not written" in line for line in run["log"])
