"""Hindi and Tamil are written and approved automatically when the English is saved (with a safety check)."""
import pytest

from .conftest import H

TA = "குழாய் இணைப்பில் கசிவு உள்ளது. அளவு 110 மிமீ இருக்க வேண்டும், சரிபார்க்கவும்."
HI = "पाइप जोड़ पर रिसाव है। लंबाई 110 मिमी होनी चाहिए, कृपया जाँच करें।"


@pytest.fixture
def auto(fake_anthropic, monkeypatch):
    from app.config import get_settings
    fake, _ = fake_anthropic
    fake.mode = "ok"
    fake.by_language = {"ta": TA, "hi": HI}
    s = get_settings()
    monkeypatch.setattr(s, "auto_translate", True)
    monkeypatch.setattr(s, "auto_approve_translations", True)
    yield fake
    fake.by_language = None


def new_complaint(admin, desc):
    r = admin.post("/api/admin/complaints", json={
        "complaint_type": "single", "plant": "Doddaballapur Plant - 1030",
        "parts": [{"part_number": "1826A12301", "description": desc, "quantity_rejected": 2}]}, headers=H)
    assert r.status_code == 201 or r.status_code == 200, r.text
    return r.json()


def test_new_complaint_gets_approved_hindi_and_tamil(admin, auto):
    d = new_complaint(admin, "Leak at the pipe joint. Length must be 110 mm.")
    p = d["parts"][0]
    assert p["translation_state"] == "approved" and p["hindi_translation_state"] == "approved"
    assert p["translation"]["auto_approved"] and p["hindi_translation"]["auto_approved"]
    assert not d.get("warnings")
    assert admin.post(f"/api/admin/complaints/{d['id']}/publish", headers=H).status_code == 200
    lst = admin.get("/api/admin/complaints?auto_approved=true&status=all", headers=H).json()
    assert any(x["id"] == d["id"] for x in lst["items"])


def test_missing_number_is_not_approved_automatically(admin, auto):
    d = new_complaint(admin, "Pitch distance oversize: 112.5 mm against 110 mm.")   # 112.5 is not in the replies
    p = d["parts"][0]
    assert p["translation_state"] == "draft" and p["hindi_translation_state"] == "draft"
    assert any("112.5" in w for w in d["warnings"])


def test_editing_english_rewrites_and_reapproves(admin, auto):
    d = new_complaint(admin, "Leak at the pipe joint. Length must be 110 mm.")
    pid = d["parts"][0]["id"]
    first = d["parts"][0]["translation"]["id"]
    r = admin.put(f"/api/admin/parts/{pid}", json={"description": "Leak at the brazed joint. Length 110 mm."}, headers=H)
    p = r.json()["parts"][0]
    assert p["translation"]["id"] != first and p["translation_state"] == "approved"


def test_person_edit_is_saved_as_approved(admin, auto):
    d = new_complaint(admin, "Leak at the pipe joint. Length must be 110 mm.")
    pid = d["parts"][0]["id"]
    r = admin.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": TA + " மீண்டும்."}, headers=H)
    p = r.json()["parts"][0]
    assert p["translation_state"] == "approved" and not p["translation"]["auto_approved"]


def test_switch_off_keeps_the_manual_flow(admin, fake_anthropic):
    fake, _ = fake_anthropic
    fake.requests.clear()
    d = new_complaint(admin, "Leak at the pipe joint.")
    assert d["parts"][0]["translation_state"] == "none" and not fake.requests
