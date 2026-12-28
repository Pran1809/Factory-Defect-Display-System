"""Supabase Storage for photos and videos, tested against an in-memory stand-in for the bucket.

The stand-in has the same methods the app uses on the real SupabaseStore (which wraps the official supabase client),
so uploads, signed links, direct browser uploads, deletes and the migration of old local files are all exercised
without network access or real credentials.
"""
import hashlib
import shutil
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from .conftest import H, add_media, image_bytes, mp4_bytes, new_complaint, part


class FakeBucket:
    name = "supabase"

    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.issued_upload_links: list[str] = []
        self.fail = False

    def _check(self):
        from app.services.media_store import StorageError
        if self.fail:
            raise StorageError("File storage is not reachable right now (test). Please try again.")

    def put(self, key, src, content_type):
        self._check()
        assert key not in self.objects, "the app must never overwrite an object"
        self.objects[key] = (Path(src).read_bytes(), content_type)

    def size(self, key):
        self._check()
        return len(self.objects[key][0]) if key in self.objects else None

    def signed_url(self, key, fresh=False):
        self._check()
        self.fresh_links = getattr(self, "fresh_links", 0) + (1 if fresh else 0)
        return f"https://fake-project.supabase.co/storage/v1/object/sign/defect-media/{key}?token=read-{key}"

    def remaining(self, key):
        return 3600

    def upload_url(self, key):
        self._check()
        self.issued_upload_links.append(key)
        return {"url": f"https://fake-project.supabase.co/storage/v1/object/upload/sign/defect-media/{key}?token=up",
                "token": "up"}

    def browser_put(self, key, data: bytes, content_type="application/octet-stream"):
        """What the browser does with the one-time link."""
        assert key in self.issued_upload_links
        self.objects[key] = (data, content_type)

    def fetch_to(self, key, dest, limit):
        self._check()
        if key not in self.objects:
            raise FileNotFoundError(key)
        data = self.objects[key][0]
        if len(data) > limit:
            return len(data)
        Path(dest).write_bytes(data)
        return len(data)

    def remove(self, keys):
        for k in keys:
            self.objects.pop(k, None)


@pytest.fixture
def use_fake(monkeypatch):
    """Install a stand-in bucket (with fake credentials); returns a function that swaps in another one."""
    from app.config import get_settings
    from app.services import media_store
    s = get_settings()
    monkeypatch.setattr(s, "media_storage", "local")  # uploads stay local unless a test switches them (see `bucket`)
    monkeypatch.setattr(s, "supabase_url", "https://fake-project.supabase.co")
    monkeypatch.setattr(s, "supabase_secret_key", "sb_secret_test_value_never_shown")
    old = media_store._stores.get("supabase")
    media_store.set_store("supabase", FakeBucket())
    yield lambda fake: media_store.set_store("supabase", fake) or fake
    if old is None:
        media_store._stores.pop("supabase", None)
    else:
        media_store.set_store("supabase", old)


@pytest.fixture
def bucket(admin, use_fake, monkeypatch):
    """New uploads go to the (fake) Supabase bucket for one test."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "media_storage", "supabase")
    return use_fake(FakeBucket())


def jpg(name, color=(10, 120, 200)):
    return (name, image_bytes("JPEG", color=color), "image/jpeg")


def two_parts(admin):
    r = new_complaint(admin, part_list=[part(part_number="SB-1"), part(part_number="SB-2")], complaint_type="multiple")
    assert r.status_code == 201, r.text
    d = r.json()
    return d["id"], [p["id"] for p in d["parts"]]


def rows(cid):
    from app.db import SessionLocal
    from app.models import MediaAttachment
    with SessionLocal() as db:
        return db.execute(select(MediaAttachment).where(MediaAttachment.complaint_id == cid)
                          .order_by(MediaAttachment.id)).scalars().all()


def test_upload_goes_to_bucket_not_local_disk(admin, bucket):
    from app.config import get_settings
    cid, (p1, p2) = two_parts(admin)
    r = add_media(admin, cid, [jpg("ok.jpg"), ("clip.mp4", mp4_bytes(), "video/mp4")], part_id=p1, label="correct")
    assert r.status_code == 201, r.text
    r = add_media(admin, cid, [jpg("bad.jpg", (200, 10, 10))], part_id=p2, label="defective")
    assert r.status_code == 201, r.text
    stored = rows(cid)
    assert [(m.part_id, m.label, m.storage_backend) for m in stored] == [
        (p1, "correct", "supabase"), (p1, "correct", "supabase"), (p2, "defective", "supabase")]
    for m in stored:  # same folder layout as before, content byte-for-byte, checksum recorded
        assert m.stored_filename.startswith(f"complaint_{cid}/")
        data, ctype = bucket.objects[m.stored_filename]
        assert hashlib.sha256(data).hexdigest() == m.sha256 and ctype == m.mime_type
        assert not (get_settings().upload_path / m.stored_filename).exists()
    d = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    assert [sorted(x["original_filename"] for x in p["media"]) for p in d["parts"]] == [["clip.mp4", "ok.jpg"], ["bad.jpg"]]
    assert "supabase.co" not in str(d) and "sb_secret" not in str(d)  # no storage links or keys in the API


def test_file_link_redirects_to_signed_url_with_access_rules(admin, bucket, app_client):
    cid, (p1, _) = two_parts(admin)
    assert add_media(admin, cid, [jpg("one.jpg")], part_id=p1).status_code == 201
    m = rows(cid)[0]
    url = f"/api/media/{m.id}/file"
    r = admin.get(url, headers=H, follow_redirects=False)  # administrator: allowed while unpublished
    assert r.status_code == 302 and r.headers["location"].startswith("https://fake-project.supabase.co/")
    assert r.headers["cache-control"].startswith("private") and "sb_secret" not in r.headers["location"]
    admin.post("/api/auth/logout", headers=H)
    try:
        assert app_client.get(url, follow_redirects=False).status_code == 404  # public: hidden until published
    finally:
        r = admin.post("/api/auth/login", json={"username": "admin", "password": "Plant#Quality26"}, headers=H)
        assert r.status_code == 200


def test_tv_retry_gets_a_fresh_link_that_is_never_cached(admin, bucket):
    """A TV player that failed asks again with ?retry=: it gets a newly signed link and the redirect is not cached
    (the normal address keeps its cacheable redirect)."""
    cid, (p1, _) = two_parts(admin)
    assert add_media(admin, cid, [jpg("one.jpg")], part_id=p1).status_code == 201
    m = rows(cid)[0]
    r = admin.get(f"/api/media/{m.id}/file?v=abc", headers=H, follow_redirects=False)
    assert r.status_code == 302 and "max-age" in r.headers["cache-control"] and bucket.fresh_links == 0
    r = admin.get(f"/api/media/{m.id}/file?v=abc&retry=k1-1", headers=H, follow_redirects=False)
    assert r.status_code == 302 and r.headers["cache-control"] == "no-store" and bucket.fresh_links == 1
    assert r.headers["location"].startswith("https://fake-project.supabase.co/")


def test_storage_outage_is_a_clear_error_and_keeps_nothing(admin, bucket):
    cid, (p1, _) = two_parts(admin)
    bucket.fail = True
    r = add_media(admin, cid, [jpg("a.jpg")], part_id=p1)
    assert r.status_code == 502 and r.json()["code"] == "storage_unavailable"
    assert "secret" not in r.text.lower()
    assert rows(cid) == [] and bucket.objects == {}


def test_invalid_and_oversized_files_never_reach_the_bucket(admin, bucket, monkeypatch):
    from app.config import get_settings
    cid, (p1, _) = two_parts(admin)
    assert add_media(admin, cid, [("fake.jpg", b"not an image at all", "image/jpeg")], part_id=p1).status_code == 400
    assert add_media(admin, cid, [("trunc.mp4", mp4_bytes(truncated=True), "video/mp4")], part_id=p1).status_code == 400
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    r = add_media(admin, cid, [jpg("big.jpg")], part_id=p1)
    assert r.status_code == 413 and r.json()["code"] == "too_large"
    assert bucket.objects == {} and rows(cid) == []


def test_delete_removes_only_that_object(admin, bucket):
    cid, (p1, p2) = two_parts(admin)
    add_media(admin, cid, [jpg("a.jpg", (1, 2, 3)), jpg("b.jpg", (4, 5, 6))], part_id=p1)
    add_media(admin, cid, [jpg("c.jpg", (7, 8, 9))], part_id=p2, label="defective")
    a, b, c = rows(cid)
    assert admin.delete(f"/api/admin/media/{a.id}", headers=H).status_code == 200
    assert set(bucket.objects) == {b.stored_filename, c.stored_filename}
    assert admin.delete(f"/api/admin/parts/{p2}", headers=H).status_code == 200
    assert set(bucket.objects) == {b.stored_filename}
    assert admin.delete(f"/api/admin/complaints/{cid}", headers=H).status_code == 200
    assert bucket.objects == {}


# ---------------------------------------------------------------- direct uploads (browser -> bucket)

def ask(admin, cid, pid, label="correct", name="big.mp4", size=4096, ctype="video/mp4"):
    return admin.post(f"/api/admin/complaints/{cid}/media/upload-url", headers=H,
                      json={"part_id": pid, "label": label, "filename": name, "size": size, "content_type": ctype})


def done(admin, cid, ticket):
    return admin.post(f"/api/admin/complaints/{cid}/media/complete", headers=H, json={"ticket": ticket})


def test_direct_upload_flow(admin, bucket):
    cid, (p1, p2) = two_parts(admin)
    assert admin.get("/api/admin/upload-limits", headers=H).json()["direct_upload"] is True
    video = mp4_bytes(8192)
    r = ask(admin, cid, p2, label="defective", size=len(video))
    assert r.status_code == 200, r.text
    link = r.json()
    assert link["path"].startswith(f"complaint_{cid}/") and link["path"].endswith(".mp4")
    assert "sb_secret" not in r.text and link["upload_url"].startswith("https://fake-project.supabase.co/")
    bucket.browser_put(link["path"], video, "video/mp4")
    r = done(admin, cid, link["ticket"])
    assert r.status_code == 201, r.text
    p = next(x for x in r.json()["parts"] if x["id"] == p2)
    assert [(m["original_filename"], m["label"], m["media_type"]) for m in p["media"]] == [("big.mp4", "defective", "video")]
    (m,) = rows(cid)
    assert m.storage_backend == "supabase" and m.sha256 == hashlib.sha256(video).hexdigest() and m.size_bytes == len(video)
    r = done(admin, cid, link["ticket"])  # sent again (a retry): no second row
    assert r.status_code in (200, 201) and len(rows(cid)) == 1


def test_direct_upload_checks(admin, bucket):
    from app.config import get_settings
    cid, (p1, _) = two_parts(admin)
    s = get_settings()
    r = ask(admin, cid, p1, name="huge.jpg", ctype="image/jpeg", size=(s.max_upload_mb + 1) * 1024 * 1024)
    assert r.status_code == 413 and r.json()["code"] == "too_large"
    assert ask(admin, cid, p1, name="x.gif", ctype="image/gif").status_code == 400
    other, (op1, _) = two_parts(admin)
    assert ask(admin, cid, op1).status_code == 404
    assert bucket.issued_upload_links == []
    # the content that arrived is checked: a non-image is removed from the bucket again and nothing is recorded
    link = ask(admin, cid, p1, name="photo.jpg", ctype="image/jpeg", size=100).json()
    bucket.browser_put(link["path"], b"this is not a photo" * 10)
    assert done(admin, cid, link["ticket"]).status_code == 400
    assert link["path"] not in bucket.objects and rows(cid) == []
    # declared as a photo but actually a video: rejected (limits are counted per kind)
    link = ask(admin, cid, p1, name="sneaky.jpg", ctype="image/jpeg", size=100).json()
    bucket.browser_put(link["path"], mp4_bytes())
    assert done(admin, cid, link["ticket"]).status_code == 400 and rows(cid) == []
    # never uploaded / tampered ticket / ticket used for another complaint
    link = ask(admin, cid, p1, name="ghost.jpg", ctype="image/jpeg", size=100).json()
    r = done(admin, cid, link["ticket"])
    assert r.status_code == 400 and r.json()["code"] == "upload_missing"
    r = done(admin, cid, link["ticket"][:-3] + "abc")
    assert r.status_code == 400 and r.json()["code"] == "bad_ticket"
    r = done(admin, other, link["ticket"])
    assert r.status_code == 400 and r.json()["code"] == "bad_ticket"


def test_direct_upload_respects_per_category_limits(admin, bucket, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "max_videos_per_part", 1)
    cid, (p1, _) = two_parts(admin)
    link = ask(admin, cid, p1).json()
    bucket.browser_put(link["path"], mp4_bytes())
    assert done(admin, cid, link["ticket"]).status_code == 201
    r = ask(admin, cid, p1)
    assert r.status_code == 400 and r.json()["code"] == "too_many_files"
    assert ask(admin, cid, p1, label="defective").status_code == 200  # INCORRECT has its own allowance


def test_direct_upload_off_with_local_storage(admin, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "media_storage", "local")  # independent of keys in the developer's .env
    cid, (p1, _) = two_parts(admin)
    assert admin.get("/api/admin/upload-limits", headers=H).json()["direct_upload"] is False
    assert ask(admin, cid, p1).json()["code"] == "direct_upload_off"


# ---------------------------------------------------------------- migration of existing local files

def test_migration_is_safe_resumable_and_keeps_relationships(admin, use_fake):
    """Files uploaded while storage was local are copied to the bucket, verified, then marked; local files stay."""
    from app.config import get_settings
    from app.db import SessionLocal
    from app.services.media_migration import migrate
    cid, (p1, p2) = two_parts(admin)
    assert add_media(admin, cid, [jpg("l1.jpg", (9, 9, 9)), ("l1.mp4", mp4_bytes(), "video/mp4")], part_id=p1).status_code == 201
    assert add_media(admin, cid, [jpg("l2.jpg", (8, 8, 8))], part_id=p2, label="defective").status_code == 201
    assert add_media(admin, cid, [jpg("gone.jpg", (7, 7, 7))], part_id=p2, label="defective").status_code == 201
    mine = rows(cid)
    assert {m.storage_backend for m in mine} == {"local"}
    up = get_settings().upload_path
    before = {m.stored_filename: (up / m.stored_filename).read_bytes() for m in mine}
    missing = mine[3]
    shutil.move(up / missing.stored_filename, up / (missing.stored_filename + ".away"))  # a lost local file
    fake = use_fake(FakeBucket())
    ours = lambda rep: [r for r in rep.results if r["complaint_id"] == cid]  # noqa: E731

    dry = migrate(SessionLocal, apply=False)
    assert sorted(r["status"] for r in ours(dry)) == ["missing_local", "would_upload", "would_upload", "would_upload"]
    assert fake.objects == {} and {m.storage_backend for m in rows(cid)} == {"local"}

    first = migrate(SessionLocal, apply=True)
    got = {r["path"]: r["status"] for r in ours(first)}
    assert got[missing.stored_filename] == "missing_local"
    assert sorted(v for k, v in got.items() if k != missing.stored_filename) == ["migrated"] * 3
    after = rows(cid)
    assert [(m.id, m.part_id, m.label, m.original_filename, m.stored_filename) for m in after] == \
        [(m.id, m.part_id, m.label, m.original_filename, m.stored_filename) for m in mine]  # relationships kept
    assert [m.storage_backend for m in after] == ["supabase", "supabase", "supabase", "local"]
    for key, data in before.items():  # local files untouched; bucket copies identical
        if key != missing.stored_filename:
            assert (up / key).read_bytes() == data and fake.objects[key][0] == data

    again = migrate(SessionLocal, apply=True)  # resumable: nothing is uploaded twice
    assert [r["status"] for r in ours(again)] == ["missing_local"]

    # an interrupted earlier run: object already in the bucket, row still local -> verified, not re-uploaded
    shutil.move(up / (missing.stored_filename + ".away"), up / missing.stored_filename)
    fake.objects[missing.stored_filename] = (before[missing.stored_filename], "image/jpeg")
    last = migrate(SessionLocal, apply=True)
    assert [r["status"] for r in ours(last)] == ["verified_existing"]
    assert all(m.storage_backend == "supabase" for m in rows(cid))

    r = admin.get(f"/api/media/{mine[0].id}/file", headers=H, follow_redirects=False)  # now served from the bucket
    assert r.status_code == 302 and "supabase.co" in r.headers["location"]


def test_migration_never_marks_a_bad_copy(admin, use_fake):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.services.media_migration import migrate
    cid, (p1, _) = two_parts(admin)
    assert add_media(admin, cid, [jpg("c1.jpg", (3, 3, 3))], part_id=p1).status_code == 201
    (m,) = rows(cid)
    mine = lambda rep: [r["status"] for r in rep.results if r["id"] == m.id and r["table"] == "media"]  # noqa: E731

    class Corrupting(FakeBucket):
        def put(self, key, src, content_type):
            self.objects[key] = (b"corrupted" + Path(src).read_bytes()[9:], content_type)

    fake = use_fake(Corrupting())
    assert mine(migrate(SessionLocal, apply=True)) == ["verify_failed"]
    assert rows(cid)[0].storage_backend == "local" and m.stored_filename not in fake.objects
    # a different object already at the same path is a conflict: never overwritten, never marked
    fake2 = use_fake(FakeBucket())
    fake2.objects[m.stored_filename] = (b"someone else's file", "image/jpeg")
    assert mine(migrate(SessionLocal, apply=True)) == ["conflict"]
    assert fake2.objects[m.stored_filename][0] == b"someone else's file" and rows(cid)[0].storage_backend == "local"
    # a local file edited after upload is reported and left alone
    fake3 = use_fake(FakeBucket())
    path = get_settings().upload_path / m.stored_filename
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"x")
        assert mine(migrate(SessionLocal, apply=True)) == ["local_changed"] and fake3.objects == {}
    finally:
        path.write_bytes(original)


def test_signed_links_are_reused_while_fresh(monkeypatch):
    """The real store asks Supabase for a new viewing link only when the cached one is past half its life."""
    from app.config import get_settings
    from app.services.media_store import SupabaseStore
    calls = []

    class FakeBucketApi:
        def create_signed_url(self, key, ttl):
            calls.append((key, ttl))
            return {"signedURL": f"https://x.supabase.co/storage/v1/object/sign/defect-media/{key}?token={len(calls)}"}

    s = SupabaseStore()
    monkeypatch.setattr(s, "bucket", lambda: FakeBucketApi())
    monkeypatch.setattr(get_settings(), "supabase_signed_url_seconds", 3600)
    a = s.signed_url("complaint_1/a.jpg")
    assert s.signed_url("complaint_1/a.jpg") == a and len(calls) == 1
    s._signed["complaint_1/a.jpg"] = (a, time.time() + 100)  # nearly expired
    assert s.signed_url("complaint_1/a.jpg") != a and len(calls) == 2


def test_fresh_links_bypass_the_cache_at_most_once_a_minute(monkeypatch):
    """fresh=True asks Supabase for a new link, but not more than once a minute per file (no flooding)."""
    from app.config import get_settings
    from app.services.media_store import SupabaseStore
    calls = []

    class FakeBucketApi:
        def create_signed_url(self, key, ttl):
            calls.append((key, ttl))
            return {"signedURL": f"https://x.supabase.co/storage/v1/object/sign/defect-media/{key}?token={len(calls)}"}

    s = SupabaseStore()
    monkeypatch.setattr(s, "bucket", lambda: FakeBucketApi())
    monkeypatch.setattr(get_settings(), "supabase_signed_url_seconds", 3600)
    a = s.signed_url("complaint_1/v.mp4")
    assert s.signed_url("complaint_1/v.mp4", fresh=True) == a and len(calls) == 1  # just issued: still fresh
    s._signed["complaint_1/v.mp4"] = (a, time.time() + 3600 - 120)  # issued two minutes ago
    b = s.signed_url("complaint_1/v.mp4", fresh=True)
    assert b != a and len(calls) == 2
    assert s.signed_url("complaint_1/v.mp4") == b and len(calls) == 2  # the new link is reused normally


def test_secrets_never_leave_the_server(admin, bucket):
    """Neither the API nor the built frontend contains the Supabase key."""
    from app.config import BACKEND_DIR
    for path in ("/api/admin/upload-limits", "/api/public/display", "/api/auth/me"):
        body = admin.get(path, headers=H).text
        assert "sb_secret" not in body and "fake-project.supabase.co" not in body
    dist = BACKEND_DIR.parent / "frontend" / "dist"
    if dist.exists():
        for f in dist.rglob("*.js"):
            text = f.read_text(encoding="utf-8", errors="ignore")
            assert "SUPABASE_SECRET" not in text and "sb_secret_" not in text and "service_role" not in text
