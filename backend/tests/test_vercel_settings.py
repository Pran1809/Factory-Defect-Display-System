"""Vercel-only rules: SECRET_KEY required, HTTPS-only cookie, Anthropic time limits. Local behaviour unchanged."""
from pathlib import Path

import pytest

from app import config
from app.config import ConfigurationError, Settings, get_settings
from app.services import translator
from .conftest import H

GOOD_KEY = "k" * 40


def fresh(**kw) -> Settings:
    """Settings built only from the arguments and defaults (no backend/.env, so no real values are read)."""
    return Settings(_env_file=None, **kw)


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch):
    """conftest puts test values for these into the environment; these tests need the built-in defaults."""
    for name in ("SECRET_KEY", "COOKIE_SECURE", "ANTHROPIC_TIMEOUT_SECONDS", "ANTHROPIC_MAX_RETRIES",
                 "FUNCTION_MAX_SECONDS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def vercel(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")


@pytest.fixture
def local(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)


@pytest.fixture
def no_disk(monkeypatch):
    """Fail the test if anything tries to create a folder or write a file (Vercel's disk is read-only)."""
    def refuse(*a, **k):
        raise AssertionError("tried to write to disk")
    monkeypatch.setattr(Path, "mkdir", refuse)
    monkeypatch.setattr(Path, "write_text", refuse)


# ---------------------------------------------------------------- SECRET_KEY
@pytest.mark.parametrize("value, words", [(None, "is not set"), ("", "is not set"), ("   ", "is not set"),
                                          ("short-key", "too short (9 characters)")])
def test_vercel_refuses_missing_or_short_secret_key_before_touching_disk(vercel, no_disk, value, words):
    with pytest.raises(ConfigurationError) as e:
        fresh(secret_key=value).resolved_secret_key()
    msg = str(e.value)
    assert words in msg and "SECRET_KEY" in msg and "Environment Variables" in msg and "32" in msg
    if value and value.strip():
        assert value not in msg  # the (wrong) value itself is never shown


def test_vercel_accepts_a_long_enough_secret_key(vercel, no_disk):
    assert fresh(secret_key=f"  {GOOD_KEY}  ").resolved_secret_key() == GOOD_KEY


def test_local_still_creates_and_reuses_a_key_file(local, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path)
    first = fresh().resolved_secret_key()
    assert len(first) >= 32 and (tmp_path / "data" / "secret_key").read_text().strip() == first
    assert fresh().resolved_secret_key() == first


def test_local_read_only_folder_gives_a_clear_error(local, monkeypatch):
    def refuse(*a, **k):
        raise PermissionError("read-only")
    monkeypatch.setattr(Path, "mkdir", refuse)
    with pytest.raises(ConfigurationError, match="SECRET_KEY is not set"):
        fresh().resolved_secret_key()


def test_vercel_login_without_secret_key_returns_a_clear_503(admin, vercel, monkeypatch):
    monkeypatch.setattr(get_settings(), "secret_key", None)
    r = admin.post("/api/auth/login", json={"username": "admin", "password": "Plant#Quality26"}, headers=H)
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "server_misconfigured" and "SECRET_KEY is not set" in r.json()["message"]


# ---------------------------------------------------------------- cookie
def test_cookie_is_always_secure_on_vercel(vercel):
    assert fresh(cookie_secure=False).cookie_secure is True


def test_cookie_setting_unchanged_locally(local):
    assert fresh(cookie_secure=False).cookie_secure is False
    assert fresh(cookie_secure=True).cookie_secure is True


# ---------------------------------------------------------------- Anthropic time limits
def test_local_ai_limits_unchanged(local):
    assert fresh().ai_limits() == (60.0, 2)
    assert fresh(anthropic_timeout_seconds=90, anthropic_max_retries=3).ai_limits() == (90.0, 3)


@pytest.mark.parametrize("max_seconds", [60, 30, 120, 300])
@pytest.mark.parametrize("timeout, retries", [(60, 2), (40, 1), (10, 0), (200, 5)])
def test_vercel_ai_worst_case_fits_in_the_function_limit(vercel, max_seconds, timeout, retries):
    s = fresh(function_max_seconds=max_seconds, anthropic_timeout_seconds=timeout, anthropic_max_retries=retries)
    t, r = s.ai_limits()
    assert r <= 1 and t > 0
    worst = t * (r + 1) + 4.0 * r          # every attempt times out, plus the back-off pause before the retry
    assert worst <= max(10.0, max_seconds - 10), (t, r, worst)
    assert t <= timeout                     # never longer than what was configured


def test_vercel_default_gives_one_retry_inside_300_seconds(vercel):
    # vercel.json maxDuration is 300 s (the TAFE sync and the root-cause AI need it): one retry, full 60 s attempts
    t, r = fresh().ai_limits()
    assert r == 1 and t == pytest.approx(60.0)


def test_60_second_limit_still_gives_one_retry(vercel):
    t, r = fresh(function_max_seconds=60).ai_limits()
    assert r == 1 and t == pytest.approx(23.0)


def test_anthropic_client_uses_the_vercel_limits(vercel, monkeypatch):
    seen = {}

    class FakeAnthropic:
        def __init__(self, **kw):
            seen.update(kw)

    s = get_settings()
    monkeypatch.setattr(s, "ai_translation_enabled", True)
    monkeypatch.setattr(s, "anthropic_api_key", "sk-ant-test-key")
    monkeypatch.setattr(translator.anthropic, "Anthropic", FakeAnthropic)
    translator._client()
    assert (seen["timeout"], seen["max_retries"]) == s.ai_limits()
    assert seen["max_retries"] <= 1 and seen["timeout"] * 2 + 4 <= s.function_max_seconds - 10
