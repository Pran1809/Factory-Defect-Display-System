"""Customer requirements are hidden from the app since 21/12/2026, but the column and every stored value are KEPT
(migration 0012 is non-destructive; 0013 only re-creates the column where an earlier 0012 dropped it)."""
from sqlalchemy import inspect

from .conftest import H, new_complaint


def test_the_column_and_its_values_are_kept(admin):
    from app.db import SessionLocal, get_engine
    from app.models import Complaint
    cols = {c["name"] for c in inspect(get_engine()).get_columns("complaints")}
    assert "customer_requirements" in cols and "material" in cols
    cid = new_complaint(admin).json()["id"]
    with SessionLocal() as db:                       # a complaint from before 21/12/2026
        db.get(Complaint, cid).customer_requirements = "Historical: no burr allowed."
        db.commit()
    d = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    assert "customer_requirements" not in d          # not shown
    r = admin.put(f"/api/admin/complaints/{cid}", json={"material": "EN8"}, headers=H)
    assert r.status_code == 200
    with SessionLocal() as db:
        assert db.get(Complaint, cid).customer_requirements == "Historical: no burr allowed."   # edits keep it


def test_an_old_page_that_still_sends_it_works_and_nothing_is_stored(admin):
    from app.db import SessionLocal
    from app.models import Complaint
    r = new_complaint(admin, customer_requirements="Old browser tab still sends this.")
    assert r.status_code == 201, r.text
    d = r.json()
    assert "customer_requirements" not in d
    r = admin.put(f"/api/admin/complaints/{d['id']}", json={"customer_requirements": "x", "material": "EN8"}, headers=H)
    assert r.status_code == 200 and r.json()["material"] == "EN8" and "customer_requirements" not in r.json()
    with SessionLocal() as db:
        assert db.get(Complaint, d["id"]).customer_requirements is None    # ignored, never written


def test_tv_feed_never_shows_it(admin):
    from app.db import SessionLocal
    from app.models import Complaint
    cid = new_complaint(admin).json()["id"]
    with SessionLocal() as db:
        db.get(Complaint, cid).customer_requirements = "SECRET-REQ-TEXT"
        db.commit()
    admin.post(f"/api/admin/complaints/{cid}/publish", headers=H)
    assert "SECRET-REQ-TEXT" not in admin.get("/api/public/display").text
