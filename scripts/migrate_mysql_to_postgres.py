"""Copy the whole application database from MySQL into PostgreSQL (for example Supabase).

Connection strings are read from backend/.env (or environment variables) and never printed with passwords:
    SOURCE_DATABASE_URL   the MySQL database to copy FROM   (default: DATABASE_URL, if that is MySQL)
    TARGET_DATABASE_URL   the PostgreSQL database to copy TO (must be empty)

    DRY RUN (default; reads MySQL, only looks at PostgreSQL, writes nothing anywhere):
        backend\\.venv\\Scripts\\python.exe scripts\\migrate_mysql_to_postgres.py
    Only read MySQL (do not contact PostgreSQL at all):
        backend\\.venv\\Scripts\\python.exe scripts\\migrate_mysql_to_postgres.py --source-only
    IMPORT (after reviewing the dry run; builds the schema in an empty database, then imports):
        backend\\.venv\\Scripts\\python.exe scripts\\migrate_mysql_to_postgres.py --apply --create-schema

Options:
    --check-storage   also confirm (read-only) that every photo/video recorded as stored in Supabase is in the bucket
    --no-rls          do not enable Row Level Security on the imported tables (not recommended on Supabase)

MySQL is never changed. The PostgreSQL import is one transaction, verified (row counts and a SHA-256 digest of every
row of every table, plus the id sequences) before it is committed; any difference rolls it back completely.
A JSON report is written to logs/db-migration-<time>[-dryrun].json.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def env_value(key: str) -> str | None:
    if os.environ.get(key):
        return os.environ[key]
    env = ROOT / "backend" / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == key:
                return v.split(" #")[0].strip().strip('"').strip("'") or None
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Copy the database from MySQL to PostgreSQL (dry run by default).")
    ap.add_argument("--apply", action="store_true", help="really import into PostgreSQL (default: dry run)")
    ap.add_argument("--create-schema", action="store_true", help="with --apply: build the schema in an empty database")
    ap.add_argument("--source-only", action="store_true", help="dry run that does not contact PostgreSQL")
    ap.add_argument("--check-storage", action="store_true", help="confirm Supabase objects of media rows exist (read-only)")
    ap.add_argument("--no-rls", action="store_true", help="do not enable Row Level Security")
    args = ap.parse_args()
    if args.apply and args.source_only:
        print("--source-only is only for dry runs.")
        return 2

    from app.db import is_postgres
    from app.services import db_copy

    src_url = env_value("SOURCE_DATABASE_URL")
    if not src_url:
        main_url = env_value("DATABASE_URL")
        src_url = main_url if main_url and not is_postgres(main_url) else None
    tgt_url = None if args.source_only else env_value("TARGET_DATABASE_URL")
    if not src_url:
        print("Set SOURCE_DATABASE_URL (the MySQL database) in backend\\.env.")
        return 2
    if not args.source_only and not tgt_url:
        print("Set TARGET_DATABASE_URL (the empty PostgreSQL database) in backend\\.env, or use --source-only.")
        return 2

    print(("IMPORT into PostgreSQL" if args.apply else "DRY RUN (nothing is written anywhere)"))
    source = target = None
    try:
        source = db_copy.copy_engine(src_url)
        target = db_copy.copy_engine(tgt_url) if tgt_url else None
        rep = db_copy.run(source, target, apply=args.apply, create_schema=args.create_schema,
                          rls=not args.no_rls, check_storage=args.check_storage)
    except Exception as e:  # noqa: BLE001 - every failure is reported safely, never with a traceback full of data
        print(f"\nSTOPPED: {db_copy.safe_error(e)}")
        if args.apply and not isinstance(e, db_copy.CopyError):
            print("Nothing was committed unless the line 'committed' was printed above; the import is one transaction.")
        return 1
    finally:
        for eng in (source, target):
            if eng is not None:
                eng.dispose()

    print()
    if args.apply:
        print("Verified before commit and again afterwards: every table has the same rows (count + SHA-256 digest).")
        print("ID sequences moved past the highest ids: " + ", ".join(f"{k}>{v}" for k, v in rep.sequences.items()))
        print(f"Row Level Security enabled on {len(rep.rls)} table(s)." if rep.rls else "Row Level Security NOT enabled.")
    for note in rep.notes:
        print(note)
    print(f"Report: {db_copy.write_report(rep, ROOT / 'logs')}")
    if rep.storage.get("missing"):
        print(f"WARNING: {len(rep.storage['missing'])} media object(s) recorded as in Supabase are missing from the bucket.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
