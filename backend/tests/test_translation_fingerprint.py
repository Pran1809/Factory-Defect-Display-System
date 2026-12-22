"""The translation fingerprint (16/12/2026): only the text a translation is written from - the part's description
(plus the customer requirements STORED on older complaints: the field is hidden since 21/12/2026, but old
translations were written from it) - decides whether Hindi / Tamil must be written again. Editing background fields (material,
quantities, category, part number, ...) makes no AI call and keeps every approval; a person's translation is never
overwritten; translations stored with the older fingerprint stay valid and survive background edits; failed
translations keep their retry rules; number checks still apply. Fake Anthropic server only."""
import json
from types import SimpleNamespace as NS

from .conftest import H
from .test_auto_translate import set_mode
from .test_translation_workflow import ai, calls  # noqa: F401  (the fake Anthropic fixture)

DESC = "Bore 40.20 mm against 40.00 +/- 0.05 mm on part 8811F02001. 4 of 60 rejected."
HI = "बोर 8811F02001 का व्यास 40.20 mm है, सीमा 40.00 +/- 0.05 mm है। 60 में से 4 अस्वीकृत।"
TA = "துளை 8811F02001 விட்டம் 40.20 mm; அனுமதி 40.00 +/- 0.05 mm. 60 இல் 4 நிராகரிக்கப்பட்டது."
DESC2 = "Bore 40.30 mm against 40.00 +/- 0.05 mm on part 8811F02001. 4 of 60 rejected."
HI2 = "बोर 8811F02001 का व्यास 40.30 mm है, सीमा 40.00 +/- 0.05 mm है। 60 में से 4 अस्वीकृत।"
TA2 = "துளை 8811F02001 விட்டம் 40.30 mm; அனுமதி 40.00 +/- 0.05 mm. 60 இல் 4 நிராகரிக்கப்பட்டது."


def create(admin, desc=DESC):
    body = {"complaint_type": "single", "plant": "Madurai K Patti - 1000", "quantity_supplied": 60,
            "material": "EN8", "parts": [{"part_number": "8811F02001", "description": desc, "quantity_rejected": 4,
                                          "defect_category": "Dimensional"}]}
    r = admin.post("/api/admin/complaints", json=body, headers=H)
    assert r.status_code in (200, 201), r.text
    return r.json()


def detail(admin, cid):
    return admin.get(f"/api/admin/complaints/{cid}", headers=H).json()


def states(d):
    p = d["parts"][0]
    return p["hindi_status"]["status"], p["tamil_status"]["status"]


BACKGROUND_EDITS = [
    ("complaint", {"material": "EN19"}), ("complaint", {"quantity_supplied": 75}),
    ("complaint", {"plant": "Doddaballapur - 1030"}), ("complaint", {"inspection_date": "2026-12-01"}),
    ("part", {"quantity_rejected": 9}), ("part", {"defect_category": "Surface"}), ("part", {"part_number": "8811F02009"}),
]


def edit(admin, d, kind, body):
    url = f"/api/admin/complaints/{d['id']}" if kind == "complaint" else f"/api/admin/parts/{d['parts'][0]['id']}"
    r = admin.put(url, json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_fingerprint_covers_only_the_translated_text():
    from app.services.lifecycle import legacy_source_hash, source_hash
    c = NS(part_name="pn", part_number="PID", drawing_number="D", batch_number="B",
           material="mat", quantity_supplied=100, machine_number="M1", plant="1000")
    p = NS(description="text", defect_category="Burr", quantity_rejected=3, part_number="AB-1")
    h, old = source_hash(c, p), legacy_source_hash(c, p)
    assert h != old and len(h) == 64                    # fits the existing column, never equal to a legacy value
    for obj, field, value in ((c, "material", "x"), (c, "quantity_supplied", 1), (c, "batch_number", "B2"),
                              (c, "machine_number", "M9"), (c, "part_name", "q"), (c, "part_number", "P2"),
                              (c, "drawing_number", "D2"), (c, "plant", "1030"), (p, "defect_category", "Dent"),
                              (p, "quantity_rejected", 8), (p, "part_number", "AB-2")):
        setattr(obj, field, value)
        assert source_hash(c, p) == h, field            # background fields never change it
    p.description = "text changed"
    assert source_hash(c, p) != h
    p.description = "  text  "                            # surrounding spaces are not a change
    assert source_hash(c, p) == h
    c.customer_requirements = "   "
    assert source_hash(c, p) == h                        # blank requirements are the same as none


def test_fingerprints_of_existing_translations_still_match():
    """Hiding customer requirements must not make approved translations look outdated. A complaint without
    requirements keeps an empty value in their place; a complaint that HAS stored requirements keeps them in its
    fingerprint, exactly as its translations were written (so no new AI call, and they stay on the TV)."""
    import hashlib
    import json
    from app.services.lifecycle import HASH_VERSION, hash_matches, source_hash
    def written(*v):
        return hashlib.sha256(json.dumps([HASH_VERSION, *v], ensure_ascii=False).encode()).hexdigest()
    assert source_hash(NS(), NS(description="text")) == written("text", "")
    assert source_hash(NS(customer_requirements=None), NS(description="text")) == written("text", "")
    old = NS(customer_requirements=" No burr on the edge. ", part_name=None, part_number=None, drawing_number=None,
             batch_number=None, material=None, quantity_supplied=None, machine_number=None)
    p = NS(description="text", defect_category=None, quantity_rejected=None, part_number=None)
    assert source_hash(old, p) == written("text", "No burr on the edge.")
    assert hash_matches(written("text", "No burr on the edge."), old, p)
    assert not hash_matches(written("text", ""), old, p)   # the requirements really are part of it


def test_old_complaint_with_requirements_keeps_its_tv_translations(admin, ai):
    """An approved translation of a complaint that has stored requirements (written before 21/12/2026) stays on
    the TV after the upgrade and after background edits, with no AI call."""
    from app.db import SessionLocal
    from app.models import Complaint, DefectivePart
    from app.services.lifecycle import source_hash
    set_mode(None)
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    assert states(d) == ("approved", "approved")
    with SessionLocal() as db:                           # as it was before: requirements stored, hashes over them
        c = db.get(Complaint, d["id"])
        c.customer_requirements = "Bore must be within tolerance."
        p = db.get(DefectivePart, d["parts"][0]["id"])
        for t in [*p.translations, *p.hindi_translations]:
            t.source_hash = source_hash(c, p)
        db.commit()
    n = len(ai.requests)
    d = detail(admin, d["id"])
    assert states(d) == ("approved", "approved") and "customer_requirements" not in d
    for kind, body in BACKGROUND_EDITS[:3]:
        d = edit(admin, d, kind, body)
        assert states(d) == ("approved", "approved"), body
    assert admin.post(f"/api/admin/complaints/{d['id']}/publish", headers=H).status_code == 200
    tv = next(c for c in admin.get("/api/public/display").json()["complaints"] if c["id"] == d["id"])
    blob = json.dumps(tv, ensure_ascii=False)
    assert HI in blob and TA in blob and "Bore must be within tolerance." not in blob
    assert len(ai.requests) == n                         # no AI call at all
    with SessionLocal() as db:
        assert db.get(Complaint, d["id"]).customer_requirements == "Bore must be within tolerance."   # kept


def test_background_edits_make_no_ai_call_and_keep_approvals(admin, ai):
    set_mode(None)                                       # default: write and approve automatically
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    assert states(d) == ("approved", "approved") and len(calls(ai)) == 2
    n = len(ai.requests)
    for kind, body in BACKGROUND_EDITS:
        d = edit(admin, d, kind, body)
        assert len(ai.requests) == n, (body, len(ai.requests) - n)          # zero AI calls (incl. shortening)
        assert states(d) == ("approved", "approved"), body
        assert d["parts"][0]["translation_state"] == "approved" and d["parts"][0]["hindi_translation_state"] == "approved"
    tv = next(c for c in admin.get("/api/public/display").json()["complaints"] if c["id"] == d["id"]) \
        if admin.post(f"/api/admin/complaints/{d['id']}/publish", headers=H).status_code == 200 else None
    assert tv and tv["parts"][0]["hindi_text"] == HI and tv["parts"][0]["tamil_text"] == TA   # still shown on the TV


def test_text_edits_retranslate_each_language_once(admin, ai):
    set_mode(None)
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    ai.by_language = {"hi": HI2, "ta": TA2}
    ai.requests.clear()
    d = edit(admin, d, "part", {"description": DESC2})
    assert sorted("hi" if "Hindi" in str(r["body"]["system"]) else "ta" for r in calls(ai)) == ["hi", "ta"]
    assert states(d) == ("approved", "approved")
    assert d["parts"][0]["hindi_translation"]["hindi_text"] == HI2
    ai.requests.clear()
    edit(admin, d, "part", {"description": DESC2})                           # the same text again: nothing to do
    assert len(ai.requests) == 0


def test_a_persons_translation_is_never_overwritten(admin, ai):
    set_mode(None)
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    pid = d["parts"][0]["id"]
    mine = HI + " (जाँचा गया)"
    r = admin.post(f"/api/admin/parts/{pid}/translations/approve", json={"hindi_text": mine}, headers=H)
    assert r.status_code == 200, r.text
    n = len(ai.requests)
    for kind, body in BACKGROUND_EDITS:                                      # background edits: still approved, no call
        d = edit(admin, d, kind, body)
    assert len(ai.requests) == n
    p = d["parts"][0]
    assert p["hindi_translation"]["hindi_text"] == mine and p["hindi_status"]["status"] == "approved"
    assert p["hindi_status"]["protected"] is True
    ai.by_language = {"hi": HI2, "ta": TA2}
    ai.requests.clear()
    d = edit(admin, d, "part", {"description": DESC2})                       # the English text changes
    p = d["parts"][0]
    assert [("Hindi" in str(r["body"]["system"])) for r in calls(ai)] == [False]   # only the AI's Tamil is rewritten
    assert p["hindi_translation"]["hindi_text"] == mine                      # the person's text is kept ...
    assert p["hindi_status"]["status"] == "needs_review"                     # ... and flagged for a person to check
    assert p["tamil_status"]["status"] == "approved"
    r = admin.post(f"/api/admin/parts/{pid}/translations/generate", json={"langs": ["hi"]}, headers=H)
    assert detail(admin, d["id"])["parts"][0]["hindi_translation"]["hindi_text"] == mine   # not without confirmation


def test_legacy_fingerprints_stay_valid_and_survive_background_edits(admin, ai):
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.lifecycle import legacy_source_hash, source_hash
    set_mode(None)
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    with SessionLocal() as db:                           # as stored before 16/12/2026
        c = db.get(Complaint, d["id"])
        p = c.parts[0]
        old = legacy_source_hash(c, p)
        for t in [*p.translations, *p.hindi_translations]:
            t.source_hash = old
        db.commit()
    d = detail(admin, d["id"])
    assert states(d) == ("approved", "approved")         # still valid with the old fingerprint
    n = len(ai.requests)
    d = edit(admin, d, "complaint", {"material": "EN24"})   # a background edit that changes the OLD fingerprint
    d = edit(admin, d, "part", {"quantity_rejected": 11})
    assert len(ai.requests) == n and states(d) == ("approved", "approved")
    with SessionLocal() as db:                           # moved to the new fingerprint, nothing else changed
        c = db.get(Complaint, d["id"])
        p = c.parts[0]
        assert {t.source_hash for t in [*p.translations, *p.hindi_translations]} == {source_hash(c, p)}
        assert all(t.is_approved for t in [*p.translations, *p.hindi_translations])
    ai.by_language = {"hi": HI2, "ta": TA2}
    d = edit(admin, d, "part", {"description": DESC2})   # a real text change still refreshes them
    assert d["parts"][0]["hindi_translation"]["hindi_text"] == HI2 and states(d) == ("approved", "approved")


def test_failed_translations_keep_their_retry_rules(admin, ai):
    from app.db import SessionLocal
    from app.models import Complaint
    from app.services.auto_translate import AUTO_ATTEMPTS
    from app.services.lifecycle import legacy_source_hash
    set_mode(None)
    ai.mode = "overloaded"
    d = create(admin)                                    # the complaint is created although the AI failed
    assert states(d) == ("failed", "failed")
    # automatic retries on later saves stop after AUTO_ATTEMPTS for the same English (background edits do not
    # reset the count any more, so a failing AI is not called on every save)
    for i in range(AUTO_ATTEMPTS + 2):
        d = edit(admin, d, "complaint", {"quantity_supplied": 100 + i})
    errs = [d["parts"][0][k]["error"] for k in ("hindi_status", "tamil_status")]
    assert all(e and e["attempts"] == AUTO_ATTEMPTS for e in errs), errs
    n = len(ai.requests)
    edit(admin, d, "part", {"defect_category": "Crack"})
    assert len(ai.requests) == n                         # limit reached: no automatic call
    # a failure record written with the old fingerprint still counts
    with SessionLocal() as db:
        c = db.get(Complaint, d["id"])
        p = c.parts[0]
        e = json.loads(p.translation_errors)
        for lang in e:
            e[lang]["hash"] = legacy_source_hash(c, p)
        p.translation_errors = json.dumps(e)
        db.commit()
    d = detail(admin, d["id"])
    assert d["parts"][0]["hindi_status"]["error"]["attempts"] == AUTO_ATTEMPTS
    # a person's retry still works
    ai.mode, ai.by_language = "ok", {"hi": HI, "ta": TA}
    r = admin.post("/api/admin/translations/retry-failed", headers=H)
    assert r.status_code == 200 and r.json()["succeeded"] >= 2
    assert states(detail(admin, d["id"])) == ("approved", "approved")
    # a new English text starts a fresh count
    ai.mode = "overloaded"
    d = edit(admin, d, "part", {"description": DESC2})
    assert d["parts"][0]["hindi_status"]["error"]["attempts"] == 1
    ai.mode = "ok"


def test_number_checks_still_block_automatic_approval(admin, ai):
    set_mode(None)
    ai.by_language = {"hi": HI, "ta": TA}
    d = create(admin)
    ai.by_language = {"hi": HI.replace("40.20", "40.30"), "ta": TA}          # Hindi with a wrong measurement
    d = edit(admin, d, "part", {"description": DESC.replace("4 of 60", "5 of 60")})
    hs = d["parts"][0]["hindi_status"]
    assert hs["status"] == "needs_review" and any("5" in x or "40.20" in x for x in hs["problems"]), hs
    assert d["parts"][0]["tamil_status"]["status"] == "needs_review"          # Tamil still says 4, not 5
