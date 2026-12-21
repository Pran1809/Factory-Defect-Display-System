"""Customer requirements were removed from the project on 21/12/2026 (migration 0012)."""
from sqlalchemy import inspect

from .conftest import H, new_complaint


def test_the_column_is_gone_from_the_database(admin):
    from app.db import get_engine
    cols = {c["name"] for c in inspect(get_engine()).get_columns("complaints")}
    assert "customer_requirements" not in cols and "material" in cols


def test_an_old_page_that_still_sends_it_works_and_nothing_is_stored(admin):
    r = new_complaint(admin, customer_requirements="Old browser tab still sends this.")
    assert r.status_code == 201, r.text
    d = r.json()
    assert "customer_requirements" not in d
    r = admin.put(f"/api/admin/complaints/{d['id']}", json={"customer_requirements": "x", "material": "EN8"}, headers=H)
    assert r.status_code == 200 and r.json()["material"] == "EN8" and "customer_requirements" not in r.json()
