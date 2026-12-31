"""End-to-end API tests: complaint lifecycle, per-part Tamil / Hindi explanations, publishing and the TV feed."""
import json

import pytest

from .conftest import H, add_media, image_bytes, mp4_bytes, new_complaint, part

TAMIL = ("வாடிக்கையாளர் BR-2207 பாகத்தில் (Part Name: Mounting Bracket, Drawing DRG-55-0193, Batch B2611-07) "
         "விளிம்பில் burr இருப்பதைக் கண்டறிந்தார். 500 பாகங்களில் 42 பாகங்கள் நிராகரிக்கப்பட்டன.\n"
         "• அனைத்து விளிம்புகளிலும் burr இருக்கக் கூடாது.\n• துளை விட்டம் 8.00 ±0.05 mm இருக்க வேண்டும்.")

TAMIL_SHORT = ("வாடிக்கையாளர் BR-2207 பாகத்தில் விளிம்பில் கூர்மையான burr இருப்பதைக் கண்டறிந்தார். "
               "42 பாகங்கள் நிராகரிக்கப்பட்டன. அனுப்பும் முன் விளிம்புகளை நன்றாகச் சரிபார்க்கவும்.")

HINDI_SHORT = ("जांच किए गए 100 पाइपों में से 12 पाइपों का बाहरी व्यास 50.25-50.38 mm पाया गया, जो निर्धारित सीमा 50.00 ± 0.10 mm से अधिक है। "
               "इन पाइपों को असेंबली के समय फिटिंग में समस्या हो सकती है। इसलिए पाइपों के आकार की जांच करें।")

REQ = "No burr allowed on any edge. Hole diameter must be 8.00 ±0.05 mm."


def single(admin, **kw):
    r = new_complaint(admin, part_list=[part()], material="SPCC 2.0 mm", **kw)
    assert r.status_code == 201, r.text
    return r.json()


def published(admin, cid):
    r = admin.post(f"/api/admin/complaints/{cid}/publish", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "published", r.text
    return feed_item(admin, cid)


def feed_item(admin, cid):
    return next(x for x in admin.get("/api/public/display").json()["complaints"] if x["id"] == cid)


def test_auth_protection(app_client):
    anon = app_client.__class__(app_client.app)
    assert anon.get("/api/admin/stats", headers=H).status_code == 401
    r = app_client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}, headers=H)
    assert r.status_code == 401 and "password_hash" not in r.text
    assert app_client.post("/api/auth/login", json={"username": "admin", "password": "x"}).status_code == 403  # no CSRF header


def test_full_lifecycle(admin, fake_anthropic):
    fake, _ = fake_anthropic
    c = admin
    d = single(c)
    cid, code, pid = d["id"], d["complaint_code"], d["parts"][0]["id"]
    assert code.startswith("CMP-") and d["plant"] == "Plant A" and d["complaint_type"] == "single"
    assert d["publish_blockers"] == []  # media and explanations are optional

    # media: independent photos
    r = add_media(c, cid, [("good.jpg", image_bytes(color=(20, 160, 60)), "image/jpeg"),
                           ("bad1.png", image_bytes("PNG"), "image/png")], part_id=pid)
    assert r.status_code == 201, r.text
    media = r.json()["parts"][0]["media"]
    assert [m["media_type"] for m in media] == ["image", "image"]
    anon = c.__class__(c.app)
    assert anon.get(media[0]["url"]).status_code == 404  # not public while unpublished

    # Claude translation: the real Anthropic SDK sends our prompt and the part to /v1/messages
    fake.mode, fake.reply = "ok", TAMIL
    fake.requests.clear()
    r = c.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
    assert r.status_code == 200, r.text
    sent = fake.requests[-1]
    assert sent["path"] == "/v1/messages" and sent["key"] == "sk-ant-test-key"
    assert sent["body"]["model"] == "test-model" and sent["body"]["max_tokens"] > 0
    system, user = sent["body"]["system"], sent["body"]["messages"][0]["content"]
    assert "Keep these EXACTLY as written in English" in system and "Never more than 2 sentences" in system
    assert part()["description"] in user and "requirement" not in user.lower() and "Plant: Plant A" in user and "Part Number: BR-2207" in user
    from app.services.translator import tidy
    p = r.json()["parts"][0]
    assert p["translation"]["tamil_text"] == tidy(TAMIL) and p["translation"]["source"] == "ai"
    assert p["translation_state"] == "draft" and r.json()["publish_blockers"] == []

    edited = TAMIL + "\n• இது சரிபார்க்கப்பட்டது."
    r = c.post(f"/api/admin/parts/{pid}/translation/approve", json={"tamil_text": edited}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["translation_state"] == "approved"
    assert r.json()["parts"][0]["translation"]["source"] == "ai_edited"

    with c.websocket_connect("/ws/display") as ws:
        assert json.loads(ws.receive_text())["type"] == "hello"
        r = c.post(f"/api/admin/complaints/{cid}/publish", headers=H)
        assert r.status_code == 200 and r.json()["status"] == "published"
        assert json.loads(ws.receive_text())["type"] == "refresh"
    feed = anon.get("/api/public/display").json()
    item = next(x for x in feed["complaints"] if x["id"] == cid)
    assert item["complaint_code"] == code and item["plant"] == "Plant A"
    fp = item["parts"][0]
    assert fp["tamil_text"] == edited and fp["description"] == part()["description"] and fp["part_number"] == "BR-2207"
    assert len(fp["media"]) == 2 and anon.get(fp["media"][0]["url"]).status_code == 200  # public once published
    assert feed["settings"]["video_max_hold_seconds"] == 180 and "sk-ant" not in json.dumps(feed)

    # a new unapproved draft does not pull a published complaint off the display or change what is shown
    r = c.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": edited + " மேலும்."}, headers=H)
    assert r.json()["status"] == "published" and r.json()["parts"][0]["translation_state"] == "draft"
    assert feed_item(anon, cid)["parts"][0]["tamil_text"] == edited
    c.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H)

    # editing the English withdraws THIS part's approval; the complaint stays on the display in English only
    r = c.put(f"/api/admin/parts/{pid}", json={"description": part()["description"] + " Also dents."}, headers=H)
    assert r.json()["tamil_approval_revoked"] is True and r.json()["parts"][0]["translation_state"] == "stale"
    shown = feed_item(anon, cid)["parts"][0]
    assert shown["tamil_text"] == "" and "Also dents." in shown["description"]
    assert c.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 409  # stale
    r = c.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": TAMIL + " பள்ளங்களும் உள்ளன."}, headers=H)
    assert r.json()["parts"][0]["translation_state"] == "draft"
    assert c.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 200
    assert feed_item(anon, cid)["parts"][0]["tamil_text"].endswith("உள்ளன.")

    # removing media keeps it published; unpublish, archive, restore, search, history, delete
    r = c.delete(f"/api/admin/media/{media[0]['id']}", headers=H)
    assert r.json()["status"] == "published" and len(r.json()["parts"][0]["media"]) == 1
    assert c.post(f"/api/admin/complaints/{cid}/unpublish", headers=H).json()["status"] == "unpublished"
    assert c.post(f"/api/admin/complaints/{cid}/archive", headers=H).json()["status"] == "archived"
    assert c.get("/api/admin/stats", headers=H).json()["archived"] >= 1
    assert c.post(f"/api/admin/complaints/{cid}/restore", headers=H).json()["status"] == "unpublished"
    assert c.get("/api/admin/complaints?q=BR-2207", headers=H).json()["total"] >= 1
    assert c.get("/api/admin/complaints?q=Plant A", headers=H).json()["total"] >= 1
    assert c.get("/api/admin/complaints?q=nothing-matches-this", headers=H).json()["total"] == 0
    actions = [e["action"] for e in c.get(f"/api/admin/complaints/{cid}/history", headers=H).json()]
    assert {"published", "tamil_approval_revoked", "unpublished", "media_added", "part_edited"} <= set(actions)
    assert c.delete(f"/api/admin/complaints/{cid}", headers=H).status_code == 200
    assert c.get(f"/api/admin/complaints/{cid}", headers=H).status_code == 404


@pytest.mark.parametrize("mode,status,code", [
    ("bad_key", 502, "invalid_api_key"), ("rate_limit", 429, "rate_limited"),
    ("no_model", 502, "model_unavailable"), ("na", 502, "empty_translation"),
    ("no_credit", 402, "insufficient_credit"), ("overloaded", 502, "upstream_error"), ("slow", 504, "timeout"),
])
def test_translation_errors(admin, fake_anthropic, mode, status, code):
    fake, _ = fake_anthropic
    d = single(admin)
    fake.mode = mode
    r = admin.post(f"/api/admin/parts/{d['parts'][0]['id']}/translation/generate", headers=H)
    fake.mode = "ok"
    assert r.status_code == status and r.json()["code"] == code, r.text
    assert admin.get(f"/api/admin/complaints/{d['id']}", headers=H).json()["parts"][0]["translation"] is None
    # a failed explanation never blocks publishing
    assert published(admin, d["id"])["parts"][0]["tamil_text"] == ""


def test_identifier_warning(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = new_complaint(admin, part_list=[part(description="Part BR-2207 has burrs. 42 rejected.")]).json()
    fake.mode = "ok"
    fake.reply = "வாடிக்கையாளர் விளிம்பில் கூர்மையான burr இருப்பதைக் கண்டறிந்தார். 42 பாகங்கள் நிராகரிக்கப்பட்டன."
    r = admin.post(f"/api/admin/parts/{d['parts'][0]['id']}/translation/generate", headers=H)
    assert r.status_code == 200 and any("BR-2207" in w for w in r.json()["warnings"])


def test_sequential_ids(admin):
    codes = [single(admin)["complaint_code"] for _ in range(3)]
    nums = [int(x.rsplit("-", 1)[1]) for x in codes]
    assert nums == sorted(nums) and len(set(nums)) == 3


def test_create_validation(admin):
    ok = {"complaint_type": "single", "plant": "CHN-01", "parts": [part()]}
    assert admin.post("/api/admin/complaints", json=ok, headers=H).status_code == 201
    # Plant is required for a new complaint
    for bad in (dict(ok, plant=""), dict(ok, plant="   "), {k: v for k, v in ok.items() if k != "plant"}):
        r = admin.post("/api/admin/complaints", json=bad, headers=H)
        assert r.status_code == 422 and "plant" in r.json()["fields"], r.text
    # a Single-Part complaint has exactly one part, a Multiple-Part complaint at least one
    assert admin.post("/api/admin/complaints", json=dict(ok, parts=[part(), part()]), headers=H).status_code == 422
    assert admin.post("/api/admin/complaints", json=dict(ok, parts=[]), headers=H).status_code == 422
    assert admin.post("/api/admin/complaints", json=dict(ok, complaint_type="multiple", parts=[part()]), headers=H).status_code == 201
    # description required, part number and category optional, quantity must be a whole number >= 0
    r = admin.post("/api/admin/complaints", json=dict(ok, parts=[part(description="  ")]), headers=H)
    assert r.status_code == 422
    r = admin.post("/api/admin/complaints", json=dict(ok, parts=[{"description": "Only a description."}]), headers=H)
    assert r.status_code == 201 and r.json()["parts"][0]["part_number"] is None
    assert admin.post("/api/admin/complaints", json=dict(ok, parts=[part(quantity_rejected=-1)]), headers=H).status_code == 422
    # Plant can be changed but not blanked
    d = r.json()
    assert admin.put(f"/api/admin/complaints/{d['id']}", json={"plant": "Plant B"}, headers=H).json()["plant"] == "Plant B"
    assert admin.put(f"/api/admin/complaints/{d['id']}", json={"plant": ""}, headers=H).status_code == 422


@pytest.mark.parametrize("media,tamil", [(False, False), (True, False), (True, True), (False, True)],
                         ids=["nothing", "media_only", "media_and_tamil", "tamil_only"])
def test_publish_with_any_media_and_translation_combination(admin, fake_anthropic, media, tamil):
    fake, _ = fake_anthropic
    fake.mode, fake.reply = "ok", TAMIL_SHORT
    fake.requests.clear()
    d = single(admin)
    cid, pid = d["id"], d["parts"][0]["id"]
    assert d["publish_blockers"] == []
    if media:
        assert add_media(admin, cid, [("a.jpg", image_bytes(), "image/jpeg")], part_id=pid).status_code == 201
    if tamil:
        assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200
        assert admin.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 200
    assert len(fake.requests) == (1 if tamil else 0)  # Claude is called only when asked
    item = published(admin, cid)
    fp = item["parts"][0]
    assert len(fp["media"]) == int(media) and fp["tamil_text"] == (TAMIL_SHORT if tamil else "")
    assert fp["description"] == part()["description"]  # English is always shown
    for m in fp["media"]:
        assert admin.__class__(admin.app).get(m["url"]).status_code == 200
    assert admin.post(f"/api/admin/complaints/{cid}/unpublish", headers=H).json()["status"] == "unpublished"
    assert admin.post(f"/api/admin/complaints/{cid}/publish", headers=H).status_code == 200


LONG_DESC = ("12 out of 100 pipes were found with an outer diameter of 50.25-50.38 mm, exceeding the specified limit "
             "of 50.00 +/- 0.10 mm. Wall thickness on 7 pipes measured 3.62-3.70 mm against the required 4.00 +/- 0.20 mm, "
             "and 5 pipes had a straightness deviation of 2.4 mm per metre against the maximum of 1.5 mm per metre. "
             "Surface scratches deeper than 0.3 mm were seen on 9 pipes near the weld seam. This may cause fitting "
             "problems during assembly.")
LONG_TAMIL = ("சோதனை செய்யப்பட்ட 100 குழாய்களில் 12 குழாய்களின் வெளிப்புற விட்டம் 50.25–50.38 mm என பதிவாகியுள்ளது, ஆனால் அனுமதிக்கப்பட்ட அளவு 50.00 ± 0.10 mm ஆகும். "
              "7 குழாய்களின் சுவர் தடிமன் 3.62–3.70 mm ஆக உள்ளது, தேவையான அளவு 4.00 ± 0.20 mm; 5 குழாய்களில் நேர்மை வேறுபாடு மீட்டருக்கு 2.4 mm, அதிகபட்ச அளவு மீட்டருக்கு 1.5 mm. "
              "9 குழாய்களில் வெல்ட் seam அருகே 0.3 mm க்கும் ஆழமான கீறல்கள் காணப்பட்டன, இது பொருத்தும்போது சிக்கல்களை ஏற்படுத்தலாம். "
              "எனவே முழு batch ஐயும் மீண்டும் சோதித்து, ஒவ்வொரு குழாயிலும் மூன்று இடங்களில் outer diameter ஐ அளந்து, அடுத்த டெலிவரியுடன் அறிக்கையை அனுப்ப வேண்டும்.")


def test_long_description_tamil_is_saved_complete_and_shown(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = new_complaint(admin, part_list=[part(description=LONG_DESC)]).json()
    pid = d["parts"][0]["id"]
    fake.mode, fake.reply = "ok", LONG_TAMIL
    r = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
    assert r.status_code == 200, r.text
    assert len(r.json()["warnings"]) == 1 and "smaller letters" in r.json()["warnings"][0]  # long, but kept complete
    assert fake.requests[-1]["body"]["max_tokens"] >= 2000
    assert r.json()["parts"][0]["translation"]["tamil_text"] == LONG_TAMIL
    assert admin.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 200
    assert published(admin, d["id"])["parts"][0]["tamil_text"] == LONG_TAMIL


def test_incomplete_translation_is_never_saved(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = new_complaint(admin, part_list=[part(description=LONG_DESC)]).json()
    pid = d["parts"][0]["id"]
    for mode, reply in (("truncated", LONG_TAMIL), ("ok", LONG_TAMIL[:-30])):
        fake.mode, fake.reply = mode, reply
        r = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
        assert r.status_code == 502 and r.json()["code"] == "incomplete_translation" and r.json()["retryable"] is True
    assert admin.get(f"/api/admin/complaints/{d['id']}", headers=H).json()["parts"][0]["translation"] is None
    fake.mode, fake.reply = "ok", LONG_TAMIL
    assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200


def test_hindi_generate_save_approve_and_feed(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = single(admin)
    cid, pid = d["id"], d["parts"][0]["id"]
    fake.mode, fake.reply = "ok", HINDI_SHORT
    fake.requests.clear()
    r = admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
    assert r.status_code == 200, r.text
    assert "complete, accurate, natural Hindi" in fake.requests[-1]["body"]["system"]
    p = r.json()["parts"][0]
    assert p["hindi_translation"]["hindi_text"] == HINDI_SHORT and p["hindi_translation_state"] == "draft"
    assert p["translation"] is None and p["translation_state"] == "none"  # Tamil untouched
    r = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    assert r.json()["parts"][0]["hindi_translation_state"] == "approved"
    item = published(admin, cid)["parts"][0]
    assert item["hindi_text"] == HINDI_SHORT and item["tamil_text"] == ""

    fake.reply = TAMIL_SHORT
    assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200
    assert admin.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 200
    item = feed_item(admin, cid)["parts"][0]
    assert item["hindi_text"] == HINDI_SHORT and item["tamil_text"] == TAMIL_SHORT

    # editing the English withdraws BOTH approvals of that part; the complaint stays on the display
    admin.put(f"/api/admin/parts/{pid}", json={"description": part()["description"] + " Also dents."}, headers=H)
    item = feed_item(admin, cid)["parts"][0]
    assert item["hindi_text"] == "" and item["tamil_text"] == ""


def test_hindi_manual_edit_and_errors(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = single(admin)
    cid, pid = d["id"], d["parts"][0]["id"]
    assert admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H).status_code == 400
    fake.mode, fake.reply = "ok", TAMIL_SHORT  # Tamil where Hindi was asked for
    r = admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
    assert r.status_code == 502 and r.json()["code"] == "empty_translation"
    assert admin.get(f"/api/admin/complaints/{cid}", headers=H).json()["parts"][0]["hindi_translation"] is None
    fake.mode, fake.reply = "truncated", HINDI_SHORT
    r = admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
    assert r.status_code == 502 and r.json()["code"] == "incomplete_translation" and "Hindi" in r.json()["message"]
    fake.mode = "ok"
    r = admin.put(f"/api/admin/parts/{pid}/hindi", json={"hindi_text": HINDI_SHORT}, headers=H)
    assert r.json()["parts"][0]["hindi_translation_state"] == "draft"
    r = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    assert r.json()["parts"][0]["hindi_translation_state"] == "approved"
    assert r.json()["parts"][0]["hindi_translation"]["source"] == "manual"
    actions = [e["action"] for e in admin.get(f"/api/admin/complaints/{cid}/history", headers=H).json()]
    assert "hindi_approved" in actions and "hindi_edited" in actions


def test_tamil_is_tidied_and_length_checked(admin, fake_anthropic):
    fake, _ = fake_anthropic
    pid = single(admin)["parts"][0]["id"]
    fake.mode = "ok"
    fake.reply = "• " + TAMIL_SHORT.split(".")[0] + ".\n• " + "இது ஒரு சோதனை வாக்கியம்."
    text = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).json()["parts"][0]["translation"]["tamil_text"]
    assert "•" not in text and "\n" not in text
    fake.reply = "இது முதல் வாக்கியம். இது இரண்டாம் வாக்கியம். இது மூன்றாம் வாக்கியம். இது நான்காம் வாக்கியம். இது ஐந்தாம் வாக்கியம்."
    r = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
    assert any("1 to 2 sentences" in w for w in r.json()["warnings"])
    fake.reply = "இது ஒரு சிறிய சோதனை வாக்கியம்."  # short enough for the TV: no warning about length
    r = admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H)
    assert not any("1 to 2 sentences" in w for w in r.json()["warnings"])


def test_hindi_and_tamil_use_the_same_configured_anthropic_call(admin, fake_anthropic):
    fake, _ = fake_anthropic
    pid = single(admin)["parts"][0]["id"]
    fake.mode = "ok"
    fake.requests.clear()
    fake.reply = HINDI_SHORT
    assert admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H).status_code == 200
    fake.reply = TAMIL_SHORT
    assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200
    assert len(fake.requests) == 2
    for req in fake.requests:
        assert req["path"] == "/v1/messages" and req["body"]["model"] == "test-model"
        assert "temperature" not in req["body"]
    r = admin.post("/api/admin/complaints/1/does-not-exist", headers=H)  # unknown API route -> JSON 404, not a bare 405
    assert r.status_code == 404 and r.json()["code"] == "not_found" and "RUN-APPLICATION" in r.json()["message"]
    assert admin.put("/api/admin/parts/1/hindi/unknown", json={}, headers=H).status_code == 404


def test_part_number_and_plant_are_sent_to_claude_unchanged(admin, fake_anthropic):
    fake, _ = fake_anthropic
    PN = "ab-12/x_9 Rev.C"  # alphanumeric with punctuation; case and spacing matter
    d = new_complaint(admin, plant="CHN-01 (Plant 3)", part_list=[part(part_number=PN)]).json()
    pid = d["parts"][0]["id"]
    assert d["parts"][0]["part_number"] == PN and d["plant"] == "CHN-01 (Plant 3)"
    fake.mode = "ok"
    fake.requests.clear()
    fake.reply = HINDI_SHORT
    assert admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H).status_code == 200
    fake.reply = TAMIL_SHORT
    assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200
    for req in fake.requests:
        content = req["body"]["messages"][0]["content"]
        assert f"Part Number: {PN}" in content and "Plant: CHN-01 (Plant 3)" in content
    # a part without Part Number sends no Part Number line
    nop = new_complaint(admin, part_list=[{"description": "Dent on the cover."}]).json()["parts"][0]["id"]
    fake.requests.clear(); fake.reply = HINDI_SHORT
    assert admin.post(f"/api/admin/parts/{nop}/hindi/generate", headers=H).status_code == 200
    assert "Part Number" not in fake.requests[-1]["body"]["messages"][0]["content"]


def test_translation_hash_is_compatible_with_earlier_versions():
    """Approvals made before parts existed must stay valid: the legacy fingerprint keeps the same values, order and
    trailing rule, and a stored legacy fingerprint is still accepted (hash_matches)."""
    import hashlib
    from types import SimpleNamespace as NS
    from app.services.lifecycle import hash_matches, legacy_source_hash, source_hash

    def old(vals):  # the pre-parts formula
        vals = [str(v or "").strip() for v in vals]
        if not vals[-1]:
            vals.pop()
        if len(vals) == 11 and not vals[-1]:
            vals.pop()
        return hashlib.sha256(json.dumps(vals, ensure_ascii=False).encode()).hexdigest()

    for machine, part_no, qty in ((None, None, None), ("M1", None, None), (None, "AB-1", 5), ("M1", "AB-1", 0)):
        c = NS(part_name="pn", part_number="PID", drawing_number="D", batch_number="B",
               material="mat", quantity_supplied=100, machine_number=machine)
        p = NS(description="text", defect_category="Burr", quantity_rejected=qty, part_number=part_no)
        # None: no stored customer requirements (the field is hidden, its stored values still count)
        legacy = ["text", None, "pn", "PID", "D", "B", "mat", "Burr", 100, qty, machine, part_no]
        assert legacy_source_hash(c, p) == old(legacy), (machine, part_no, qty)
        assert hash_matches(old(legacy), c, p) and hash_matches(source_hash(c, p), c, p)
    # the plant does not change it (renaming a plant must not withdraw approvals)
    c = NS(customer_requirements=None, part_name=None, part_number=None, drawing_number=None, batch_number=None,
           material=None, quantity_supplied=None, machine_number=None, plant="A")
    p = NS(description="x", defect_category=None, quantity_rejected=None, part_number=None)
    h = source_hash(c, p)
    c.plant = "B"
    assert source_hash(c, p) == h
    p.part_number = "NEW"                    # background only: not part of the translated text (16/12/2026)
    assert source_hash(c, p) == h
    p.description = "y"                      # the translated text itself
    assert source_hash(c, p) != h


# Runs last: logging out signs the shared admin session out.
def test_logout_invalidates_session(app_client):
    c = app_client.__class__(app_client.app)
    c.post("/api/auth/login", json={"username": "admin", "password": "Plant#Quality26"}, headers=H)
    token = c.cookies.get("dd_session")
    assert c.get("/api/auth/me", headers=H).status_code == 200
    c.post("/api/auth/logout", headers=H)
    c.cookies.set("dd_session", token)  # replaying the old token fails
    assert c.get("/api/auth/me", headers=H).status_code == 401
