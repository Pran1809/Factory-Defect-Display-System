"""Test setup: a dedicated test database (MySQL or PostgreSQL) and a local stand-in for the Anthropic Messages HTTP API.

The stand-in server exists only for tests (tests never spend real API credit). The real
Anthropic SDK talks to it over HTTP, so request building and error handling are exercised for real.
"""
import io
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image
from sqlalchemy.engine import make_url

TEST_DB = os.environ.get("TEST_DATABASE_URL",
                         "mysql+pymysql://defect:defectpass@localhost:3306/defect_test?charset=utf8mb4")
# Hosts of hosted databases. The test suite empties its database, so it refuses to run against any of these.
HOSTED = ("supabase.co", "supabase.com", "pooler.supabase", "neon.tech", "rds.amazonaws.com", "aivencloud.com")


def check_test_database(url) -> None:
    """Refuse anything that is not clearly a disposable, local test database.
    Takes a URL object so that a failure report shows the address with the password masked (***)."""
    from sqlalchemy.engine import make_url
    u = make_url(url)
    url = u  # noqa: F841  - only the masked form appears in tracebacks from here on
    host, name = (u.host or "").lower(), (u.database or "").lower()
    if any(h in host for h in HOSTED):
        raise pytest.UsageError(f"TEST_DATABASE_URL points to a hosted database ({host}). Tests empty their database "
                                "and must only run against a local test database.")
    if "test" not in name:
        raise pytest.UsageError(f"TEST_DATABASE_URL database '{name}' does not look like a test database "
                                "(its name must contain 'test'). Tests drop every table in it.")
    for real in REAL_DATABASE_URLS:
        if make_url(real).database == u.database and (make_url(real).host or "") == (u.host or ""):
            raise pytest.UsageError("TEST_DATABASE_URL is the same database as DATABASE_URL. Use a separate test database.")


def _env_file_value(key: str) -> str | None:
    """A value from backend/.env (the application's real settings), without loading the rest."""
    from pathlib import Path
    env = Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return None
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.split(" #")[0].strip().strip('"').strip("'") or None
    return None



# The application's real database(s), captured when the tests start (the app_client fixture later points
# DATABASE_URL at the test database).
REAL_DATABASE_URLS = [u for u in (os.environ.get("DATABASE_URL"), _env_file_value("DATABASE_URL")) if u]

# ---- Isolation, applied the moment the test package loads, BEFORE any test or fixture can read the settings ----
# Environment variables override backend/.env, so nothing below can reach the real database, the real upload folder,
# the real Supabase project or the real Anthropic account.
check_test_database(make_url(TEST_DB))  # aborts the whole run for a hosted / real / non-test database
TEST_UPLOADS = tempfile.mkdtemp(prefix="defect-display-test-uploads-")
os.environ.update({
    "DATABASE_URL": TEST_DB, "INITIAL_ADMIN_USERNAME": "admin", "INITIAL_ADMIN_PASSWORD": "admin123",
    "ANTHROPIC_API_KEY": "sk-ant-test-key", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_MODEL": "test-model",
    "ANTHROPIC_MAX_RETRIES": "0", "ANTHROPIC_TIMEOUT_SECONDS": "1",
    "AI_TRANSLATION_ENABLED": "true",  # the tests talk to the local stand-in server below, never to Anthropic
    "UPLOAD_DIR": TEST_UPLOADS, "SECRET_KEY": "test-secret-key-0123456789-abcdefghijklmnop",
    "FRONTEND_DIST": "/nonexistent",
    # Supabase tests install an in-memory stand-in bucket instead of the real project.
    "MEDIA_STORAGE": "local", "SUPABASE_URL": "", "SUPABASE_SECRET_KEY": "",
    "DATABASE_SSL": "auto",
    "AUTO_TRANSLATE": "false", "AUTO_APPROVE_TRANSLATIONS": "false",
    "TAFE_SCHEDULER": "false", "TAFE_USER": "", "TAFE_PASS": "", "CRON_SECRET": "",
    "TAFE_CRED_KEY": "test-tafe-cred-key-0123456789-abcdefghij",
})


def assert_isolated() -> None:
    """Forget any settings, engine or storage client created earlier, then prove the app now points only at test
    resources. Stops the whole run otherwise (never prints connection strings)."""
    from pathlib import Path
    import app.db as appdb
    from app.config import get_settings
    from app.services import media_store
    get_settings.cache_clear()
    if appdb._engine is not None:
        appdb._engine.dispose()
        appdb._engine = appdb._SessionLocal = None
    media_store._stores.clear()
    s = get_settings()
    got, want = appdb.normalize_url(s.database_url), appdb.normalize_url(TEST_DB)
    problems = []
    if (got.host, got.port, got.database) != (want.host, want.port, want.database):
        problems.append("the database is not the test database")
    if s.storage_mode != "local" or s.supabase_secret_key or s.supabase_url:
        problems.append("Supabase storage is configured")
    if Path(TEST_UPLOADS).resolve() not in (Path(s.upload_path).resolve(), *Path(s.upload_path).resolve().parents):
        problems.append("the upload folder is not the temporary test folder")
    if s.anthropic_api_key != "sk-ant-test-key":
        problems.append("a real Anthropic key is configured")
    if problems:
        pytest.exit("Test isolation check failed: " + "; ".join(problems) + ". Nothing further was run.", returncode=3)


def reset_test_database(url: str) -> None:
    """Drop every table in the test database, on MySQL or PostgreSQL (foreign keys are handled in order)."""
    from sqlalchemy import MetaData
    from app.db import make_engine
    eng = make_engine(url, serverless=True)
    try:
        meta = MetaData()
        meta.reflect(bind=eng)
        meta.drop_all(bind=eng)
    finally:
        eng.dispose()


class FakeAnthropic(BaseHTTPRequestHandler):
    mode = "ok"
    reply = ""
    by_language = None   # {"hi": text, "ta": text}: answer by the language the system prompt asks for
    requests: list = []
    shorten_requests: list = []   # the extra "shorten for the TV" calls, kept apart so request counts stay simple

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        (FakeAnthropic.shorten_requests if str(body.get("system", "")).startswith("You shorten")
         else FakeAnthropic.requests).append({"body": body, "path": self.path, "key": self.headers.get("x-api-key") or (self.headers.get("Authorization") or "").removeprefix("Bearer ")})
        mode, status, payload = FakeAnthropic.mode, 200, None
        err = lambda t, m: {"type": "error", "error": {"type": t, "message": m}}
        if mode == "bad_key":
            status, payload = 401, err("authentication_error", "invalid x-api-key")
        elif mode == "rate_limit":
            status, payload = 429, err("rate_limit_error", "Number of request tokens has exceeded your rate limit")
        elif mode == "no_model":
            status, payload = 404, err("not_found_error", "model: test-model")
        elif mode == "no_credit":
            status, payload = 400, err("invalid_request_error", "Your credit balance is too low to access the Anthropic API.")
        elif mode == "overloaded":
            status, payload = 529, err("overloaded_error", "Overloaded")
        elif mode == "slow":
            time.sleep(2)
            payload = self._message(body, FakeAnthropic.reply)
        elif mode == "truncated":
            payload = self._message(body, FakeAnthropic.reply)
            payload["stop_reason"] = "max_tokens"
        elif mode == "na":
            payload = self._message(body, "N/A")
        else:
            payload = self._message(body, FakeAnthropic.reply)
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def _message(body, text):
        if FakeAnthropic.by_language:
            system = str(body.get("system"))
            lang = "hi" if "Hindi" in system else "ta" if "Tamil" in system else None
            if lang and system.startswith("You shorten"):
                text = FakeAnthropic.by_language.get("short_" + lang, FakeAnthropic.by_language[lang])
            elif lang:
                text = FakeAnthropic.by_language[lang]
        return {"id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}}


@pytest.fixture(scope="session")
def fake_anthropic():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAnthropic)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield FakeAnthropic, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def app_client(fake_anthropic):
    _, base_url = fake_anthropic
    os.environ["ANTHROPIC_BASE_URL"] = base_url
    assert_isolated()
    reset_test_database(TEST_DB)  # fresh schema for every test run
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        yield client
    import shutil
    shutil.rmtree(TEST_UPLOADS, ignore_errors=True)


H = {"X-Requested-With": "XMLHttpRequest"}


def image_bytes(fmt="JPEG", color=(200, 30, 30), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


def _box(kind: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


def _track(codec: bytes, handler: bytes = b"vide") -> bytes:
    """A 'trak' box with the parts the codec check reads: handler type and the first sample description."""
    hdlr = _box(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 12 + b"\x00")
    entry = _box(codec, b"\x00" * 6 + b"\x00\x01" + b"\x00" * 70)           # a sample entry (contents not read)
    stsd = _box(b"stsd", b"\x00" * 4 + (1).to_bytes(4, "big") + entry)
    return _box(b"trak", _box(b"tkhd", b"\x00" * 84)
                + _box(b"mdia", _box(b"mdhd", b"\x00" * 24) + hdlr
                       + _box(b"minf", _box(b"stbl", stsd + _box(b"stts", b"\x00" * 8)))))


def mp4_bytes(size: int = 4096, truncated: bool = False, codec: bytes = b"avc1", audio: bool = True,
              moov_last: bool = False, video: bool = True) -> bytes:
    """A structurally valid MP4 (ftyp + moov + mdat boxes) with an H.264 picture track (the format phones use with
    'Most Compatible'), unless another codec is given. Not playable, but passes the server's checks."""
    moov = _box(b"moov", _box(b"mvhd", b"\x00" * 100) + (_track(codec) if video else b"")
                + (_track(b"mp4a", b"soun") if audio else b""))
    mdat = _box(b"mdat", os.urandom(size))
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    data = ftyp + (mdat + moov if moov_last else moov + mdat)
    return data[:-200] if truncated else data


def webm_bytes(size: int = 4096) -> bytes:
    return b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\xf7\x81\x01B\xf2\x81\x04B\xf3\x81\x08B\x82\x84webm" + os.urandom(size)


@pytest.fixture(scope="session")
def admin(app_client):
    """A logged-in administrator client (the default password is changed once for the whole run)."""
    c = app_client
    r = c.post("/api/auth/login", json={"username": "admin", "password": "admin123"}, headers=H)
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    assert c.get("/api/admin/stats", headers=H).json()["code"] == "password_change_required"
    r = c.post("/api/auth/change-password", json={"current_password": "admin123", "new_password": "admin123"}, headers=H)
    assert r.status_code == 400  # the default password cannot be kept
    r = c.post("/api/auth/change-password", json={"current_password": "admin123", "new_password": "Plant#Quality26"}, headers=H)
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    return c


def part(**kw) -> dict:
    return {"part_number": "BR-2207", "defect_category": "Burr", "quantity_rejected": 42,
            "description": "Sharp burrs on the outer edge. 42 of 500 parts rejected, hole diameter must be 8.00 ±0.05 mm.", **kw}


def new_complaint(c, parts=1, plant="Plant A", **kw):
    """Create a complaint (Single-Part for one part, Multiple-Part otherwise) and return the response."""
    plist = kw.pop("part_list", None) or [part(part_number=f"PN-{i + 1}", defect_category=f"Defect {i + 1}",
                                               description=f"Defect {i + 1} on the part. {i + 3} parts rejected.",
                                               quantity_rejected=i + 3) for i in range(parts)]
    body = {"complaint_type": "single" if len(plist) == 1 and kw.get("complaint_type", "single") == "single" else "multiple",
            "plant": plant, "parts": plist, **{k: v for k, v in kw.items() if k != "complaint_type"}}
    if "complaint_type" in kw:
        body["complaint_type"] = kw["complaint_type"]
    return c.post("/api/admin/complaints", json=body, headers=H)


def add_media(c, cid, files, part_id=None, label="correct"):
    """Upload to one part in one category (label 'correct' = CORRECT, 'defective' = INCORRECT; None sends none)."""
    data = {} if part_id is None else {"part_id": str(part_id)}
    if label is not None:
        data["label"] = label
    return c.post(f"/api/admin/complaints/{cid}/media", data=data, files=[("files", f) for f in files], headers=H)
