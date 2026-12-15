"""Run a TAFE Channel sync from the PC, without any time limit. Use it for the first big backfill of past years
(the complaint history for repeat warnings and the AI), or whenever you want a sync from the command line.

Usage (from the project folder, with the project's Python):
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py                       -> the last TAFE_SYNC_DAYS days
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py --days 90
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py --from 01/01/2023 --to 31/12/2026

It reads TAFE_USER / TAFE_PASS and DATABASE_URL from backend\\.env. READ-ONLY on TAFE: it only signs in and searches.
Only notifications from the last TAFE_COMPLAINT_DAYS days become new complaints; older ones are kept as history.
TAFE only answers computers in India.
"""
import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.services.tafe_sync import SyncBusy, execute, run_json, start_manual  # noqa: E402


def day(text: str) -> date:
    return datetime.strptime(text, "%d/%m/%Y").date()


def main() -> int:
    ap = argparse.ArgumentParser(description="Read rejections from TAFE Channel into the Rejection Hub.")
    ap.add_argument("--days", type=int, help="look back this many days (default TAFE_SYNC_DAYS)")
    ap.add_argument("--from", dest="date_from", type=day, help="start date dd/mm/yyyy")
    ap.add_argument("--to", dest="date_to", type=day, help="end date dd/mm/yyyy (default today)")
    a = ap.parse_args()
    s = get_settings()
    if not s.tafe_configured:
        print("TAFE_USER and TAFE_PASS are not set in backend\\.env.")
        return 2
    to = a.date_to or date.today()
    frm = a.date_from or to - timedelta(days=(a.days or s.tafe_sync_days) - 1)
    with SessionLocal() as db:
        try:
            run = start_manual(db, frm, to, None, trigger="cli")
        except SyncBusy as e:
            print(e)
            return 3
        print(f"Syncing {frm:%d/%m/%Y} to {to:%d/%m/%Y}, plants {s.tafe_plants} ...")
        run = execute(db, run.id, budget=None)
        info = run_json(run)
    for line in info["log"]:
        print(line)
    print(f"\nResult: {info['status']}  {info['stats']}")
    return 0 if info["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
