"""Copy existing local photos and videos into the private Supabase bucket.

    DRY RUN (default, changes nothing):
        backend\\.venv\\Scripts\\python.exe scripts\\migrate_media_to_supabase.py
    APPLY (only after you have reviewed the dry run):
        backend\\.venv\\Scripts\\python.exe scripts\\migrate_media_to_supabase.py --apply

Options: --limit N (only the first N files, to try it out), --no-bucket-check (dry run without contacting Supabase).

Local files are never moved, changed or deleted. Each record is switched to Supabase only after its uploaded copy
was downloaded again and matched the local file byte for byte. Safe to stop and run again: finished files are
skipped and nothing is uploaded twice. Every result is written to logs/media-migration-<time>.jsonl.
Reads the database and Supabase settings from backend/.env (never prints them).
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

LABELS = {"would_upload": "would upload", "would_verify": "already in bucket, would verify and mark",
          "migrated": "uploaded, verified, marked", "verified_existing": "already in bucket, verified, marked",
          "missing_local": "LOCAL FILE MISSING (left as is)", "local_changed": "LOCAL FILE CHANGED (left as is)",
          "conflict": "DIFFERENT FILE IN BUCKET (not overwritten)", "verify_failed": "UPLOAD DID NOT VERIFY (not marked)",
          "storage_error": "STORAGE ERROR (not marked, run again)", "row_gone": "RECORD DELETED MEANWHILE",
          "bad_path": "INVALID PATH (left as is)"}


def main() -> int:
    ap = argparse.ArgumentParser(description="Copy local photos/videos into the Supabase bucket (dry run by default).")
    ap.add_argument("--apply", action="store_true", help="really upload and mark records (default: dry run)")
    ap.add_argument("--limit", type=int, default=None, help="only the first N files")
    ap.add_argument("--stop-on-problem", action="store_true", help="stop at the first file that fails any check")
    ap.add_argument("--no-bucket-check", action="store_true", help="dry run without contacting Supabase")
    args = ap.parse_args()

    from sqlalchemy import inspect

    from app.config import get_settings
    from app.db import SessionLocal, get_engine
    from app.services.media_migration import migrate, orphan_files

    s = get_settings()
    configured = bool(s.supabase_url and s.supabase_secret_key)
    if args.apply and not configured:
        print("Supabase is not configured. Add SUPABASE_URL and SUPABASE_SECRET_KEY to backend\\.env first.")
        return 2
    if args.apply and args.no_bucket_check:
        print("--no-bucket-check is only for dry runs.")
        return 2
    cols = {c["name"] for c in inspect(get_engine()).get_columns("media_attachments")}
    if "storage_backend" not in cols:
        print("The database is not up to date (migration 0008 missing). Start the application once, then run again.")
        return 2

    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    log = logs / f"media-migration-{time.strftime('%Y%m%d-%H%M%S')}{'' if args.apply else '-dryrun'}.jsonl"
    print(("APPLY: uploading, verifying and marking records" if args.apply else
           "DRY RUN (nothing is uploaded or changed)") + f": bucket '{s.supabase_bucket}', local folder {s.upload_path}")
    check = configured and not args.no_bucket_check
    if not check:
        print("Bucket not contacted (Supabase not configured or --no-bucket-check): local files only.")

    def show(r):
        part = f"part {r['part_id']}" if r.get("part_id") else "general"
        print(f"  {r['table']:5} #{r['id']:<6} complaint {r['complaint_id']:<4} {part:9} {str(r.get('label') or ''):9} "
              f"{r['path']:52} {LABELS.get(r['status'], r['status'])}")

    rep = migrate(SessionLocal, apply=args.apply, limit=args.limit, log_path=log, check_bucket=check, progress=show,
                  stop_on_problem=args.stop_on_problem)
    print()
    if rep.stopped:
        print("STOPPED at the first problem (--stop-on-problem). Files after it were not processed.")
    print("Summary: " + (", ".join(f"{k}: {v}" for k, v in sorted(rep.counts().items())) or "nothing to migrate"))
    orphans = orphan_files(SessionLocal)
    if orphans:
        print(f"{len(orphans)} file(s) in the upload folder belong to no record (left alone, not uploaded).")
    print(f"Details: {log}")
    if rep.problems:
        print(f"{rep.problems} file(s) need attention (see above). Fix them and run again; finished files are skipped.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
