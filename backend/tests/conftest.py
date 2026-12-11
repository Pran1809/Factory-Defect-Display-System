"""Test setup: a dedicated MySQL test database and a local stand-in for the Anthropic Messages HTTP API.

The stand-in server exists only for tests (tests never spend real API credit). The real
Anthropic SDK talks to it over HTTP, so request building and error handling are exercised for real.
"""
import io
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

TEST_DB = os.environ.get("TEST_DATABASE_URL",
                         "mysql+pymysql://defect:defectpass@localhost:3306/defect_test?charset=utf8mb4")


class FakeAnthropic(BaseHTTPRequestHandler):
    mode = "ok"
    reply = ""
    requests: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeAnthropic.requests.append({"body": body, "path": self.path, "key": self.headers.get("x-api-key") or (self.headers.get("Authorization") or "").removeprefix("Bearer ")})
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
def app_client(fake_anthropic, tmp_path_factory):
    _, base_url = fake_anthropic
    os.environ.update({
        "DATABASE_URL": TEST_DB, "INITIAL_ADMIN_USERNAME": "admin", "INITIAL_ADMIN_PASSWORD": "admin123",
        "ANTHROPIC_API_KEY": "sk-ant-test-key", "ANTHROPIC_BASE_URL": base_url, "ANTHROPIC_MODEL": "test-model",
        "ANTHROPIC_MAX_RETRIES": "0", "ANTHROPIC_TIMEOUT_SECONDS": "1",
        "UPLOAD_DIR": str(tmp_path_factory.mktemp("uploads")), "SECRET_KEY": "test-secret-key-0123456789-abcdefghijklmnop",
        "FRONTEND_DIST": "/nonexistent",
        # Tests must NEVER reach a real Supabase project, whatever backend/.env contains (environment variables
        # override .env). Supabase tests install an in-memory stand-in bucket instead.
        "MEDIA_STORAGE": "local", "SUPABASE_URL": "", "SUPABASE_SECRET_KEY": "",
    })
    from sqlalchemy import create_engine, text
    eng = create_engine(TEST_DB)
    with eng.begin() as conn:  # fresh schema for every test run
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for (t,) in conn.execute(text("SHOW TABLES")).all():
            conn.execute(text(f"DROP TABLE `{t}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    eng.dispose()
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        yield client


H = {"X-Requested-With": "XMLHttpRequest"}


def image_bytes(fmt="JPEG", color=(200, 30, 30), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


def _box(kind: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


def mp4_bytes(size: int = 4096, truncated: bool = False) -> bytes:
    """A structurally valid MP4 (ftyp + moov + mdat boxes). Not playable, but passes the server's checks."""
    data = (_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + _box(b"moov", b"\x00" * 40)
            + _box(b"mdat", os.urandom(size)))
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
