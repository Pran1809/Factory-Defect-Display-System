"""AI translation can be switched off: no Anthropic request is ever made, manual Hindi/Tamil keeps working."""
from app.config import get_settings

from .conftest import H, new_complaint
from .test_workflow import HINDI_SHORT, TAMIL_SHORT


def test_status_reports_available_without_exposing_the_key(admin):
    r = admin.get("/api/admin/ai-status", headers=H)
    assert r.status_code == 200 and r.json() == {"available": True, "reason": None, "message": None,
                                                  "auto_translate": False, "auto_approve": False,
                                                  "mode": "auto_approve"}
    assert "sk-ant" not in r.text


def test_ai_status_needs_sign_in(app_client):
    from fastapi.testclient import TestClient
    from app.main import app
    anon = TestClient(app)  # no "with": does not start the app a second time, and has no sign-in cookie
    assert anon.get("/api/admin/ai-status", headers=H).status_code == 401


def test_switched_off_sends_nothing_and_manual_text_still_works(admin, fake_anthropic, monkeypatch):
    fake, _ = fake_anthropic
    monkeypatch.setattr(get_settings(), "ai_translation_enabled", False)  # the key is still set: it must be ignored
    d = new_complaint(admin).json()
    pid = d["parts"][0]["id"]
    fake.requests.clear()

    s = admin.get("/api/admin/ai-status", headers=H).json()
    assert s["available"] is False and s["reason"] == "disabled" and "turned off" in s["message"]
    for lang in ("translation", "hindi"):
        r = admin.post(f"/api/admin/parts/{pid}/{lang}/generate", headers=H)
        assert r.status_code == 503 and r.json()["code"] == "disabled"
        assert "manually" in r.json()["message"] and "sk-ant" not in r.text
    assert fake.requests == []  # not a single request left the server

    # typing, saving and approving Hindi and Tamil by hand is unaffected
    r = admin.put(f"/api/admin/parts/{pid}/translation", json={"tamil_text": TAMIL_SHORT}, headers=H)
    assert r.status_code == 200
    r = admin.post(f"/api/admin/parts/{pid}/translation/approve", json={"tamil_text": TAMIL_SHORT}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["translation_state"] == "approved"
    r = admin.put(f"/api/admin/parts/{pid}/hindi", json={"hindi_text": HINDI_SHORT}, headers=H)
    assert r.status_code == 200
    r = admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={"hindi_text": HINDI_SHORT}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["hindi_translation_state"] == "approved"
    assert fake.requests == []


def test_missing_key_is_reported_clearly(admin, fake_anthropic, monkeypatch):
    fake, _ = fake_anthropic
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "")
    pid = new_complaint(admin).json()["parts"][0]["id"]
    fake.requests.clear()
    assert admin.get("/api/admin/ai-status", headers=H).json()["reason"] == "not_configured"
    r = admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
    assert r.status_code == 503 and r.json()["code"] == "not_configured" and "manually" in r.json()["message"]
    assert fake.requests == []
