"""Run a TAFE Channel sync from the PC, without any time limit. Use it for the first big backfill of past years
(every notification becomes a draft complaint), or whenever you want a sync from the command line.

Usage (from the project folder, with the project's Python):
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py                       -> the last TAFE_SYNC_DAYS days
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py --days 90
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py --from 01/01/2023 --to 31/12/2026 --confirm-large
  backend\\.venv\\Scripts\\python.exe scripts\\tafe_sync.py --from 15/12/2026 --to 15/12/2026 --preview

--preview: a dry run. Signs in, searches and reads details like a sync, then prints what the sync WOULD create /
update / leave unchanged / skip. Nothing is saved to the database.
--confirm-large: needed for more than 31 days or a start date more than 400 days ago (the Sync page asks the same).

It uses the TAFE login saved on the TAFE sync page (else TAFE_USER / TAFE_PASS) and DATABASE_URL from backend\\.env. READ-ONLY on TAFE: it only signs in and searches.
Every notification read becomes a draft complaint, whatever its date (nothing is published).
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
from app.services import tafe_login  # noqa: E402
from app.services.tafe_sync import RangeError, SyncBusy, check_range, execute, preview, run_json, start_manual  # noqa: E402


def day(text: str) -> date:
    return datetime.strptime(text, "%d/%m/%Y").date()


def main() -> int:
    ap = argparse.ArgumentParser(description="Read rejections from TAFE Channel into the Rejection Hub.")
    ap.add_argument("--days", type=int, help="look back this many days (default TAFE_SYNC_DAYS)")
    ap.add_argument("--from", dest="date_from", type=day, help="start date dd/mm/yyyy")
    ap.add_argument("--to", dest="date_to", type=day, help="end date dd/mm/yyyy (default today)")
    ap.add_argument("--preview", action="store_true", help="dry run: show what a sync would do, save nothing")
    ap.add_argument("--confirm-large", action="store_true", help="confirm a long range or an old start date")
    a = ap.parse_args()
    s = get_settings()
    with SessionLocal() as db:
        try:
            login = tafe_login.current(db)
        except tafe_login.LoginUnreadable as e:
            print(e)
            return 2
    if login is None:
        print("The TAFE login is not set. Enter it on the TAFE sync page.")
        return 2
    to = a.date_to or date.today()
    frm = a.date_from or to - timedelta(days=(a.days or s.tafe_sync_days) - 1)
    try:
        r = check_range(frm, to)
    except RangeError as e:
        print(e)
        return 2
    if r["large"] and not a.confirm_large:
        print("Confirm this range with --confirm-large: " + "; ".join(r["reasons"]) + ".")
        return 2
    if a.preview:
        with SessionLocal() as db:
            p = preview(db, frm, to, budget=None)
        for line in p["log"]:
            print(line)
        for n in p["notifications"]:
            extra = n.get("reason") or ", ".join(n.get("changes") or []) or n.get("complaint") or ""
            print(f"  {n['notification_no']}  {n['date'] or '-':10}  {n['plant'] or '-':5} {n['outcome']:9} {extra}")
        print(f"\nPreview {frm:%d/%m/%Y} to {to:%d/%m/%Y}: {p['counts']}  skipped: {p['skipped_reasons']}"
              f"  (nothing was saved){'  ERROR: ' + p['error'] if p['error'] else ''}")
        return 0 if p["complete"] else 1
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
