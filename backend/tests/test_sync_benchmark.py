"""Manual Sync speed, measured against the stand-in TAFE Channel with a delay on every reply.

Skipped in the normal test run. Run it on its own (it starts from an empty test database):
    set SYNC_BENCH=1
    python -m pytest tests/test_sync_benchmark.py -s

It prints, for a first sync (everything new) and a second sync (nothing changed): the time taken, the HTTP requests
TAFE received and the SQL statements sent to the database. AI steps are off, so only TAFE + database work is timed.
"""
import os
import time
from datetime import date, timedelta

import pytest
from sqlalchemy import event

from . import fake_tafe
from .conftest import H

pytestmark = pytest.mark.skipif(os.environ.get("SYNC_BENCH") != "1", reason="benchmark: set SYNC_BENCH=1")

DELAY = float(os.environ.get("SYNC_BENCH_DELAY", "0.15"))   # seconds per TAFE reply
DB_DELAY = float(os.environ.get("SYNC_BENCH_DB_DELAY", "0"))  # seconds added to every SQL statement


def ddmm(days_ago):
    return (date.today() - timedelta(days=days_ago)).strftime("%d/%m/%Y")


def dataset():
    tips1, tips2 = [], []
    for plant in ("1000", "1030"):
        for i in range(30):   # 30 TIPS I per plant: 3 pages of 10
            tips1.append({"no": f"600{plant}{i:04d}", "type": "A1", "date": ddmm(1 + i), "part": f"P{plant}-{i % 7}",
                          "desc": "PIPE", "qty": 1 + i % 3, "lot": "", "plant": plant, "rtype": "Assembly Rejection",
                          "status": "", "defects": [f"Leak at joint {i}"]})
        for i in range(12):   # 12 TIPS II per plant: 2 pages of 10
            tips2.append({"no": f"22{plant}{i:04d}", "type": "N7", "date": ddmm(2 + 3 * i), "part": f"P{plant}-{i % 5}",
                          "desc": "PIPE", "qty": 5, "lot": "", "plant": plant, "rtype": "Rework",
                          "status": "PENDING WITH VENDOR", "defects": [f"Bend angle out {i}"], "whys": ["a", "b"]})
    return tips1, tips2


@pytest.fixture()
def bench_tafe(admin):
    from app.config import get_settings
    server, url = fake_tafe.start()
    keys = ("TAFE_URL", "TAFE_USER", "TAFE_PASS", "TAFE_AUTO_AI", "TAFE_DEBUG_DIR")
    old = {k: os.environ.get(k) for k in keys}
    os.environ.update({"TAFE_URL": url, "TAFE_USER": "vendor", "TAFE_PASS": "secret-pass", "TAFE_AUTO_AI": "false",
                       "TAFE_DEBUG_DIR": ""})
    get_settings.cache_clear()
    st = fake_tafe.STATE
    st.tips1, st.tips2 = dataset()
    st.delay = DELAY
    yield st
    st.delay = 0.0
    server.shutdown()
    for k, v in old.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    get_settings.cache_clear()
    get_settings()   # load the settings again now, from the restored test environment


def _measure(admin, st, label):
    from app.db import get_engine
    engine = get_engine()
    count = {"sql": 0}

    def on_sql(*a, **k):
        count["sql"] += 1
        if DB_DELAY:
            time.sleep(DB_DELAY)   # like a database far away on the internet (Supabase)

    event.listen(engine, "before_cursor_execute", on_sql)
    hits = st.hits
    t = time.perf_counter()
    run = admin.post("/api/admin/sync/start", json={"confirmed": True, "confirm_large": True, "days": 45}, headers=H).json()
    while run["status"] == "partial":
        run = admin.post(f"/api/admin/sync/runs/{run['id']}/continue", headers=H).json()
    took = time.perf_counter() - t
    event.remove(engine, "before_cursor_execute", on_sql)
    s = run["stats"]
    print(f"\nBENCH {label}: {took:.1f} s, {st.hits - hits} TAFE requests, {count['sql']} SQL statements, "
          f"listed {s.get('listed')}, details {s.get('details_read')}, created {s.get('complaints_created')}, "
          f"status {run['status']}")
    return run


def test_manual_sync_speed(admin, bench_tafe):
    first = _measure(admin, bench_tafe, "first sync (all new)")
    assert first["status"] == "done"
    assert first["stats"]["complaints_created"] == 84 and first["stats"]["details_read"] == 84
    second = _measure(admin, bench_tafe, "second sync (no changes)")
    assert second["status"] == "done" and second["stats"]["complaints_created"] == 0
