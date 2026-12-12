"""SUPABASE_URL guard: a copied REST address (.../rest/v1) is reduced to the project address, other paths are refused,
and no message repeats the value. Fake project and key only; nothing is sent over the network."""
import httpx
import pytest

from app import main
from app.config import ConfigurationError, get_settings, normalize_supabase_url
from app.services.media_store import StorageError, SupabaseStore
from .conftest import H

PROJECT = "https://example.supabase.co"
FAKE_KEY = "sb_secret_test_value_never_shown"


@pytest.mark.parametrize("value, expected", [
    (PROJECT, PROJECT),
    (PROJECT + "/", PROJECT),
    (PROJECT + "//", PROJECT),
    (PROJECT + "/rest/v1", PROJECT),
    (PROJECT + "/rest/v1/", PROJECT),
    (PROJECT + "/rest/v1//", PROJECT),
    (f"  {PROJECT}/rest/v1/\n", PROJECT),
    ("http://127.0.0.1:54321", "http://127.0.0.1:54321"),             # Supabase running on this PC
    ("http://127.0.0.1:54321/rest/v1", "http://127.0.0.1:54321"),
])
def test_usable_addresses_become_the_project_address(value, expected):
    assert normalize_supabase_url(value) == expected


@pytest.mark.parametrize("value", [
    PROJECT + "/storage/v1",
    PROJECT + "/auth/v1",
    PROJECT + "/rest",
    PROJECT + "/rest/v2",
    PROJECT + "/rest/v1/complaints",
    PROJECT + "/rest/v1/rest/v1",
    PROJECT + "/dashboard/rest/v1",
    PROJECT + "/rest/v1?apikey=hidden-value",
    PROJECT + "#hidden-value",
    "https://user:hidden-value@example.supabase.co",
    "postgresql://user:hidden-value@db.example.supabase.co:5432/postgres",
    "example.supabase.co",
    f'"{PROJECT}"',
    "https://",
    "https://exa mple.supabase.co",
    "https://example.supabase.co:hidden-value",
    "https://[hidden-value",
    "",
])
def test_other_addresses_are_refused_without_repeating_them(value):
    with pytest.raises(ConfigurationError) as e:
        normalize_supabase_url(value)
    message = str(e.value)
    assert message.startswith("SUPABASE_URL ") and "https://YOUR-PROJECT-REF.supabase.co" in message
    assert "hidden-value" not in message and "example.supabase.co" not in message


@pytest.fixture
def requests_sent(monkeypatch):
    """The real Supabase client with fake settings; requests are recorded instead of being sent."""
    sent = []

    def send(self, request, **kwargs):
        sent.append(request)
        return httpx.Response(200, json={"signedURL": "/object/sign/defect-media/x.jpg?token=fake"}, request=request)
    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(get_settings(), "supabase_secret_key", FAKE_KEY)
    return sent


@pytest.mark.parametrize("suffix", ["", "/", "/rest/v1", "/rest/v1/"])
def test_signing_request_goes_to_the_storage_path(requests_sent, monkeypatch, suffix):
    monkeypatch.setattr(get_settings(), "supabase_url", PROJECT + suffix)
    link = SupabaseStore().signed_url("complaint_1/x.jpg")
    assert [str(r.url) for r in requests_sent] == [
        PROJECT + "/storage/v1/object/sign/defect-media/complaint_1/x.jpg"]
    assert link.startswith(PROJECT + "/storage/v1/object/sign/") and "/rest/v1" not in link


def test_unexpected_path_stops_before_any_request(requests_sent, monkeypatch):
    monkeypatch.setattr(get_settings(), "supabase_url", PROJECT + "/storage/v1")
    with pytest.raises(StorageError) as e:
        SupabaseStore().signed_url("complaint_1/x.jpg")
    assert "SUPABASE_URL contains an unexpected path" in str(e.value)
    assert FAKE_KEY not in str(e.value) and PROJECT not in str(e.value)
    assert requests_sent == []


@pytest.fixture
def supabase_mode(monkeypatch):
    monkeypatch.setattr(main.settings, "media_storage", "supabase")
    monkeypatch.setattr(main.settings, "supabase_secret_key", FAKE_KEY)
    main.STARTUP_PROBLEMS.clear()
    yield lambda url: monkeypatch.setattr(main.settings, "supabase_url", url)
    main.STARTUP_PROBLEMS.clear()


def test_vercel_health_names_a_wrong_address(app_client, monkeypatch, supabase_mode):
    monkeypatch.setenv("VERCEL", "1")
    supabase_mode(PROJECT + "/storage/v1")
    main._startup_step("media storage", main._check_media_storage)
    r = app_client.get("/api/health", headers=H)
    assert r.status_code == 503
    assert "SUPABASE_URL contains an unexpected path" in r.text
    assert FAKE_KEY not in r.text and PROJECT not in r.text


def test_vercel_health_is_ok_with_the_rest_address(app_client, monkeypatch, supabase_mode):
    monkeypatch.setenv("VERCEL", "1")
    supabase_mode(PROJECT + "/rest/v1/")
    main._startup_step("media storage", main._check_media_storage)
    assert main.STARTUP_PROBLEMS == []
    assert app_client.get("/api/health", headers=H).status_code == 200
