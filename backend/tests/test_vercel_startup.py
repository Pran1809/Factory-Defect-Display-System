"""On Vercel a failing startup step must not stop the server (Vercel's runtime would then fail every request with
"cannot import name 'vc_handler'"); it is logged and /api/health reports it. Locally a failure still stops the start."""
import pytest

from app import main
from app.config import ConfigurationError
from .conftest import H


@pytest.fixture
def clean_problems():
    main.STARTUP_PROBLEMS.clear()
    yield
    main.STARTUP_PROBLEMS.clear()


def boom():
    raise RuntimeError("could not connect to postgresql://someone:secret@db.example:5432/x")


def test_local_startup_failure_still_stops_the_start(monkeypatch, clean_problems):
    monkeypatch.delenv("VERCEL", raising=False)
    with pytest.raises(RuntimeError):
        main._startup_step("database", boom)
    assert main.STARTUP_PROBLEMS == []


def test_vercel_startup_failure_is_recorded_without_secrets(monkeypatch, clean_problems):
    monkeypatch.setenv("VERCEL", "1")
    main._startup_step("database", boom)              # does not raise
    assert len(main.STARTUP_PROBLEMS) == 1
    msg = main.STARTUP_PROBLEMS[0]
    assert msg.startswith("database: ")
    assert "secret" not in msg and "someone" not in msg and "db.example" not in msg and "://" not in msg


def test_vercel_configuration_error_message_is_kept(monkeypatch, clean_problems):
    monkeypatch.setenv("VERCEL", "1")

    def missing():
        raise ConfigurationError("SECRET_KEY is not set. Add it in Vercel.")
    main._startup_step("SECRET_KEY", missing)
    assert main.STARTUP_PROBLEMS == ["SECRET_KEY: SECRET_KEY is not set. Add it in Vercel."]


def test_vercel_local_media_storage_is_a_reported_problem_not_a_disk_write(monkeypatch, clean_problems):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setattr(main.settings, "media_storage", "local")

    def refuse(*a, **k):
        raise AssertionError("tried to create a folder on Vercel")
    monkeypatch.setattr(type(main.settings.upload_path), "mkdir", refuse)
    main._startup_step("media storage", main._check_media_storage)
    assert "MEDIA_STORAGE=supabase" in main.STARTUP_PROBLEMS[0]


def test_health_ok_when_no_problems(app_client, clean_problems):
    r = app_client.get("/api/health", headers=H)
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_health_reports_startup_problems_with_503(app_client, clean_problems):
    main.STARTUP_PROBLEMS.append("SECRET_KEY: SECRET_KEY is not set.")
    r = app_client.get("/api/health", headers=H)
    assert r.status_code == 503
    assert r.json() == {"status": "error", "problems": ["SECRET_KEY: SECRET_KEY is not set."]}


def test_entry_point_exposes_the_one_existing_app():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "api" / "index.py"
    spec = importlib.util.spec_from_file_location("vercel_entry", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.app is main.app                         # the same FastAPI instance, not a second app
    assert mod.__all__ == ["app"]
