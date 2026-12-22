"""Speed safeguards: the TV feed's query count stays flat, an unchanged feed costs no download, and a new Vercel
instance does not load libraries it rarely needs."""
import subprocess
import sys
from datetime import date, timedelta

from sqlalchemy import event

from .conftest import H, add_media, image_bytes, new_complaint, part


def _publish(admin, n, pn):
    ids = []
    for _ in range(n):
        d = new_complaint(admin, plant="Perf Plant", part_list=[part(part_number=pn), part(part_number=pn)]).json()
        cid = d["id"]
        add_media(admin, cid, [("a.jpg", image_bytes(), "image/jpeg")], part_id=d["parts"][0]["id"])
        add_media(admin, cid, [("b.jpg", image_bytes(), "image/jpeg")], part_id=d["parts"][1]["id"], label="defective")
        r = admin.post(f"/api/admin/complaints/{cid}/publish", headers=H)
        assert r.status_code == 200, r.text
        ids.append(cid)
    return ids


def _queries(admin, url, headers=None):
    from app.db import get_engine
    n = [0]
    count = lambda *a, **k: n.__setitem__(0, n[0] + 1)  # noqa: E731
    event.listen(get_engine(), "before_cursor_execute", count)
    try:
        r = admin.get(url, headers=headers or {})
    finally:
        event.remove(get_engine(), "before_cursor_execute", count)
    return r, n[0]


def test_feed_queries_do_not_grow_with_complaints(admin):
    _publish(admin, 2, "PERF-1")
    _, few = _queries(admin, "/api/public/display")
    _publish(admin, 6, "PERF-2")
    r, many = _queries(admin, "/api/public/display")
    assert r.status_code == 200 and many == few        # it used to be 2 more queries for every part on the TV


def test_feed_repeat_warning_is_the_same_with_the_batched_read(admin):
    from app.db import SessionLocal
    from app.models import PUBLISHED, Complaint, HistoryComplaint
    from app.services.repeat import RepeatIndex, complaint_repeat
    _publish(admin, 2, "PERF-3")
    with SessionLocal() as db:
        db.add_all([HistoryComplaint(row_key=f"perf-{i}", part_number="PERF-3", notification_no=f"77000{i}", category="Welding",
                                     complaint_date=date.today() - timedelta(days=20 * i)) for i in range(1, 5)])
        db.commit()
        shown = db.query(Complaint).filter(Complaint.status_code == PUBLISHED).all()
        index = RepeatIndex.for_complaints(db, shown)
        for c in shown:
            assert complaint_repeat(db, c, index) == complaint_repeat(db, c)
        hit = [complaint_repeat(db, c, index) for c in shown if any(p.part_number == "PERF-3" for p in c.parts)]
        db.query(HistoryComplaint).filter(HistoryComplaint.row_key.like("perf-%")).delete(synchronize_session=False)
        db.commit()   # other tests count the register rows
        assert hit and hit[0]["total"] == 4


def test_unchanged_feed_answers_304_without_a_body(admin):
    r = admin.get("/api/public/display")
    tag = r.headers["etag"]
    assert tag == f'"{r.json()["version"]}"' and r.headers["cache-control"] == "no-cache"
    again = admin.get("/api/public/display", headers={"If-None-Match": tag})
    assert again.status_code == 304 and again.content == b""
    other = admin.get("/api/public/display", headers={"If-None-Match": '"something-else"'})
    assert other.status_code == 200 and other.json()["version"] == r.json()["version"]


def test_a_new_server_does_not_load_the_ai_excel_or_migration_libraries():
    code = ("import sys, app.main; "
            "print(sorted(m for m in ('anthropic', 'openpyxl', 'alembic') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent))
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_translator_still_reaches_the_ai_library():
    from app.services import translator
    assert translator.anthropic.Anthropic   # loaded on first use; tests and callers that patch it still work
