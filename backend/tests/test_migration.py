"""Migration 0006 on a database that already holds complaints from the earlier versions.

Builds a scratch database at revision 0005, fills it with legacy data, upgrades to head in a separate
process (exactly what the application does at startup) and checks that nothing was lost or changed.
Runs on MySQL and PostgreSQL (the test user needs permission to create the scratch database).
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import make_engine, normalize_url

from .conftest import TEST_DB, assert_isolated

BACKEND = Path(__file__).resolve().parent.parent
TEST_URL = normalize_url(TEST_DB)
POSTGRES = TEST_URL.get_backend_name() == "postgresql"
SCRATCH = TEST_URL.set(database="defect_migration_probe")
OLD_FIELDS = ["original_complaint", "customer_requirements", "part_name", "part_number", "drawing_number",
              "batch_number", "material", "defect_category", "quantity_supplied", "quantity_rejected",
              "machine_number", "part_no"]


def old_hash(row):
    v = [str(row.get(f) or "").strip() for f in OLD_FIELDS]
    if not v[-1]:
        v.pop()
    if len(v) == 11 and not v[-1]:
        v.pop()
    return hashlib.sha256(json.dumps(v, ensure_ascii=False).encode()).hexdigest()


def alembic(target):
    code = ("from alembic import command; from app.bootstrap import alembic_config; "
            f"command.upgrade(alembic_config(), '{target}')")
    env = {**os.environ, "DATABASE_URL": SCRATCH.render_as_string(hide_password=False)}
    r = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]


@pytest.fixture()
def scratch():
    assert_isolated()
    # PostgreSQL creates databases outside a transaction, from the maintenance database "postgres"
    root = make_engine(TEST_URL.set(database="postgres" if POSTGRES else None), serverless=True,
                       isolation_level="AUTOCOMMIT")
    create = ("CREATE DATABASE defect_migration_probe" if POSTGRES
              else "CREATE DATABASE defect_migration_probe CHARACTER SET utf8mb4")
    try:
        with root.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS defect_migration_probe"))
            c.execute(text(create))
    except DBAPIError as e:  # the database user may not be allowed to create databases
        root.dispose()
        pytest.skip(f"needs permission to create the scratch database defect_migration_probe ({type(e.orig).__name__})")
    eng = make_engine(SCRATCH, serverless=True)
    yield eng
    eng.dispose()
    with root.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS defect_migration_probe"))
    root.dispose()


def test_existing_complaints_survive_the_upgrade(scratch):
    alembic("0005")
    legacy = [
        dict(complaint_code="CMP-2026-0001", customer_name="Northwind", part_name="Bracket", part_number="BR-1",
             part_no="X-77", defect_category="Burr", original_complaint="Sharp burr on edge.", customer_requirements="No burr.",
             quantity_rejected=5, quantity_supplied=100, machine_number="M1", material="SPCC", status_code="published"),
        dict(complaint_code="CMP-2026-0002", part_name="Pipe", part_number="PP-2", original_complaint="Diameter too large.",
             quantity_rejected=0, status_code="draft"),
    ]
    with scratch.begin() as c:
        for r in legacy:
            c.execute(text(f"INSERT INTO complaints ({','.join(r)}) VALUES ({','.join(':' + k for k in r)})"), r)
        for i, r in enumerate(legacy, 1):
            h = old_hash(r)
            c.execute(text("INSERT INTO tamil_translations (complaint_id,tamil_text,source,source_hash,is_approved) "
                           "VALUES (:i,'தமிழ் உரை','ai',:h,:ok)"), dict(i=i, h=h, ok=True))
            c.execute(text("INSERT INTO hindi_translations (complaint_id,hindi_text,source,source_hash,is_approved) "
                           "VALUES (:i,'हिंदी पाठ','ai',:h,:ok)"), dict(i=i, h=h, ok=False))
        c.execute(text("INSERT INTO complaint_photos (complaint_id,classification,stored_filename,original_filename,"
                       "mime_type,size_bytes,width,height,sha256,sort_order) VALUES "
                       "(1,'correct','complaint_1/a.jpg','a.jpg','image/jpeg',10,5,5,'x',0),"
                       "(1,'defective','complaint_1/b.jpg','b.jpg','image/jpeg',11,5,5,'y',0),"
                       "(1,'defective','complaint_1/c.jpg','c.jpg','image/jpeg',12,5,5,'z',1)"))
        before = [dict(r) for r in c.execute(text("SELECT * FROM complaints ORDER BY id")).mappings()]

    alembic("head")

    with scratch.begin() as c:
        after = [dict(r) for r in c.execute(text("SELECT * FROM complaints ORDER BY id")).mappings()]
        for b, a in zip(before, after):  # every historical value is untouched; only the two new columns appear
            assert {k: a[k] for k in b} == b
            assert a["complaint_type"] == "single" and a["plant"] is None
        parts = [dict(r) for r in c.execute(text("SELECT * FROM defective_parts ORDER BY complaint_id")).mappings()]
        assert len(parts) == 2 and [p["complaint_id"] for p in parts] == [1, 2]
        p1, p2 = parts
        assert (p1["part_number"], p1["defect_category"], p1["description"], p1["quantity_rejected"]) == \
               ("X-77", "Burr", "Sharp burr on edge.", 5)       # Part Number, category, text and quantity moved to the part
        assert p2["part_number"] is None and p2["quantity_rejected"] == 0
        for table in ("tamil_translations", "hindi_translations"):
            rows = c.execute(text(f"SELECT complaint_id, part_id, is_approved FROM {table} ORDER BY id")).all()
            assert [(r[0], r[1]) for r in rows] == [(1, p1["id"]), (2, p2["id"])]
        assert [bool(r[0]) for r in c.execute(text("SELECT is_approved FROM tamil_translations ORDER BY id")).all()] == [True, True]
        media = c.execute(text("SELECT part_id, media_type, stored_filename, label FROM media_attachments ORDER BY sort_order")).all()
        assert [(m[1], m[2], m[3]) for m in media] == [("image", "complaint_1/a.jpg", "correct"),
                                                       ("image", "complaint_1/b.jpg", "defective"),
                                                       ("image", "complaint_1/c.jpg", "defective")]
        assert {m[0] for m in media} == {p1["id"]}
        assert c.execute(text("SELECT COUNT(*) FROM complaint_photos")).scalar() == 3   # old table is untouched

    # the application code reads the upgraded data and the earlier approvals are still valid
    from sqlalchemy.orm import Session, selectinload
    from app.models import Complaint, DefectivePart
    from app.serializers import complaint_detail, display_json
    from app.services.lifecycle import hash_matches, legacy_source_hash
    with Session(scratch) as s:
        cs = s.query(Complaint).options(selectinload(Complaint.parts).selectinload(DefectivePart.translations),
                                        selectinload(Complaint.parts).selectinload(DefectivePart.hindi_translations),
                                        selectinload(Complaint.media)).order_by(Complaint.id).all()
        for c, legacy_row in zip(cs, legacy):
            p = c.parts[0]
            assert p.translations[0].source_hash == legacy_source_hash(c, p) == old_hash(legacy_row)
            assert hash_matches(p.translations[0].source_hash, c, p)   # still accepted by the current code
        d = complaint_detail(cs[0])
        assert d["parts"][0]["translation_state"] == "approved" and d["parts"][0]["hindi_translation_state"] == "draft"
        assert d["legacy"]["part_name"] == "Bracket" and d["legacy"]["product_id"] == "BR-1" and d["plant"] is None
        assert [m["label"] for m in d["parts"][0]["media"]] == ["correct", "defective", "defective"]
        item = display_json(cs[0])
        assert item["parts"][0]["tamil_text"] == "தமிழ் உரை" and item["parts"][0]["hindi_text"] == ""
        assert item["legacy"]["product_id"] == "BR-1"

    alembic("head")  # running it again changes nothing
    with scratch.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM defective_parts")).scalar() == 2
        assert c.execute(text("SELECT COUNT(*) FROM media_attachments")).scalar() == 3
