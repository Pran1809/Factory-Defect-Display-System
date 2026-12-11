"""Copy every table from the MySQL database into a PostgreSQL database (for example Supabase) and prove the copy.

Safe by design:
  * the source (MySQL) is only READ, in one consistent read-only snapshot
  * dry run by default: nothing is written anywhere
  * the target must already be at the same schema version (or --create-schema builds it with the app's own Alembic
    migrations) and must contain NO application data - existing data is never merged or overwritten
  * the whole import is ONE transaction: rows keep their original primary keys, yes/no columns become real
    booleans, ID sequences are moved past the highest imported id, and every table is checked (row count and a
    SHA-256 digest of every row) BEFORE commit; any difference rolls everything back
  * after commit the target is read again with a fresh connection and checked once more
  * media rows keep their stored_filename and storage_backend, so photos already in the Supabase bucket keep working
"""
from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import json
import ssl
import time
from dataclasses import dataclass, field

from sqlalchemy import Boolean, Integer, Table, func, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import ArgumentError, DBAPIError, SQLAlchemyError

from ..db import Base, DatabaseSSLError, make_engine, normalize_url
from .. import models  # noqa: F401  (registers the tables)

BATCH = 500
SEEDED = {"publication_statuses"}  # created with fixed rows by migration 0001


class CopyError(Exception):
    """A check failed. Nothing was written (or everything was rolled back)."""


def safe_url(url) -> str:
    return normalize_url(url).render_as_string(hide_password=True)


def copy_engine(url) -> Engine:
    """An engine for the copy. hide_parameters: a database error never includes the row values that were being
    written or read (password hashes, complaint text, ...)."""
    return make_engine(url, serverless=True, hide_parameters=True)


def _sqlstate(orig) -> tuple[str | None, list[str]]:
    """(error code, names of the table / column / constraint involved): never values from the rows."""
    args = getattr(orig, "args", ())
    first = args[0] if args else None
    if isinstance(first, dict):  # pg8000: the server's error fields
        names = [f"{label} {first[k]}" for k, label in (("t", "table"), ("c", "column"), ("n", "constraint"))
                 if first.get(k)]
        return first.get("C"), names
    if isinstance(first, int):  # PyMySQL: (error number, message) - the message can quote values, so it is dropped
        return str(first), []
    return None, []


HINTS = {  # PostgreSQL error codes / MySQL error numbers that have an obvious cause
    "28P01": "The user name or password was rejected.", "28000": "The user name or password was rejected.",
    "1045": "The user name or password was rejected.", "3D000": "That database does not exist.",
    "1049": "That database does not exist.", "2003": "The database server could not be reached.",
    "23505": "A row with the same key already exists.", "23503": "A row points to a missing parent row.",
    "42501": "The database user lacks a permission.",
}


def safe_error(e: BaseException) -> str:
    """A short description of an error that is safe to print: no passwords, URLs, password hashes or row contents.
    Our own errors (CopyError, DatabaseSSLError) are written to be safe and are shown in full."""
    if isinstance(e, (CopyError, DatabaseSSLError)):
        return str(e)
    cause = e.orig if isinstance(e, DBAPIError) and isinstance(e.orig, ssl.SSLError) else e
    if isinstance(cause, ssl.SSLCertVerificationError):
        return ("The database server's certificate could not be verified, so the connection was refused. Check that "
                "DATABASE_SSL_ROOT_CERT is the CA certificate from your Supabase dashboard and that the address "
                "is the one the certificate was issued for.")
    if isinstance(cause, ssl.SSLError):
        return f"The encrypted connection to the database failed ({type(cause).__name__}). Check the SSL settings."
    if isinstance(e, ArgumentError):
        return "The database address could not be read. Check its format in backend/.env (details hidden)."
    if isinstance(e, DBAPIError):
        code, names = _sqlstate(e.orig)
        kind = type(e).__name__
        if code is None and (e.connection_invalidated or isinstance(e.orig, OSError)
                             or type(e.orig).__name__ == "InterfaceError"):
            return (f"Could not connect to a database ({kind}). Check the address, password, network and SSL "
                    "settings. Details are hidden because they can contain the address.")
        where = f" ({', '.join(names)})" if names else ""
        hint = HINTS.get(code or "", "")
        return f"Database error {code or 'unknown'} ({kind}){where}.{' ' + hint if hint else ''} Row values are hidden."
    if isinstance(e, SQLAlchemyError):
        return f"Database error ({type(e).__name__}). Details are hidden because they can contain data."
    return f"Unexpected error ({type(e).__name__}). Details are hidden because they can contain data or addresses."


def tables() -> list[Table]:
    """Application tables in foreign-key order (parents before children)."""
    return list(Base.metadata.sorted_tables)


def _canon(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return bool(v)
    if isinstance(v, (int, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return str(v.normalize())
    if isinstance(v, dt.datetime):
        return v.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return hashlib.sha256(bytes(v)).hexdigest()
    return str(v)


def _fix_types(table: Table, row: dict) -> dict:
    """MySQL keeps yes/no as 0/1; PostgreSQL needs true booleans."""
    out = dict(row)
    for c in table.columns:
        if isinstance(c.type, Boolean) and out.get(c.name) is not None:
            out[c.name] = bool(out[c.name])
    return out


def _ordered(table: Table):
    return select(table).order_by(*table.primary_key.columns)


def digest_rows(table: Table, rows: list[dict]) -> tuple[int, str]:
    """(row count, SHA-256 of every row in primary-key order, values normalised so MySQL and PostgreSQL agree)."""
    h = hashlib.sha256()
    cols = [c.name for c in table.columns]
    for row in rows:
        fixed = _fix_types(table, row)
        h.update(json.dumps([_canon(fixed[c]) for c in cols], ensure_ascii=False).encode("utf-8"))
        h.update(b"\n")
    return len(rows), h.hexdigest()


def read_rows(conn: Connection, table: Table) -> list[dict]:
    return [dict(r) for r in conn.execute(_ordered(table)).mappings()]


def digest(conn: Connection, table: Table) -> tuple[int, str]:
    return digest_rows(table, read_rows(conn, table))


def alembic_version(conn: Connection) -> str | None:
    if "alembic_version" not in inspect(conn).get_table_names():
        return None
    return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def code_head() -> str:
    from alembic.script import ScriptDirectory
    from ..bootstrap import alembic_config
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def serial_tables(conn: Connection) -> list[Table]:
    return [t for t in tables() if len(t.primary_key.columns) == 1
            and isinstance(list(t.primary_key.columns)[0].type, Integer)
            and list(t.primary_key.columns)[0].autoincrement in (True, "auto")
            and conn.dialect.name == "postgresql"]


def reset_sequences(conn: Connection) -> dict[str, int]:
    """Move each id sequence past the highest imported id, so the next new row gets a free id."""
    out = {}
    for t in serial_tables(conn):
        pk = list(t.primary_key.columns)[0].name
        seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": t.name, "c": pk}).scalar()
        if not seq:
            raise CopyError(f"table {t.name} has no id sequence")
        top = conn.execute(select(func.max(t.c[pk]))).scalar()
        conn.execute(text("SELECT setval(CAST(:s AS regclass), :v, :called)"),
                     {"s": seq, "v": top or 1, "called": top is not None})
        out[t.name] = top or 0
    return out


def check_sequences(conn: Connection) -> list[str]:
    problems = []
    for t in serial_tables(conn):
        pk = list(t.primary_key.columns)[0].name
        seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": t.name, "c": pk}).scalar()
        last, called = conn.execute(text(f"SELECT last_value, is_called FROM {seq}")).one()
        top = conn.execute(select(func.max(t.c[pk]))).scalar() or 0
        nxt = last + 1 if called else last
        if nxt <= top:
            problems.append(f"{t.name}: next id would be {nxt}, but {top} is already used")
    return problems


def enable_rls(conn: Connection) -> list[str]:
    """Row Level Security with no policies: Supabase's public Data API (anon / authenticated keys) can read or
    change nothing. The application connects as the tables' owner, which RLS does not restrict."""
    names = [t.name for t in tables()] + ["alembic_version"]
    for n in names:
        conn.execute(text(f'ALTER TABLE "{n}" ENABLE ROW LEVEL SECURITY'))
    return names


@dataclass
class Report:
    apply: bool
    source: str = ""
    target: str = ""
    source_version: str | None = None
    target_version: str | None = None
    tables: dict = field(default_factory=dict)
    sequences: dict = field(default_factory=dict)
    rls: list = field(default_factory=list)
    storage: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    ok: bool = False
    committed: bool = False

    def to_json(self) -> str:
        return json.dumps(self.__dict__, indent=1, ensure_ascii=False, default=str)


def _check_engines(source: Engine, target: Engine | None):
    if source.dialect.name != "mysql":
        raise CopyError(f"The source must be MySQL (got {source.dialect.name}).")
    if target is not None and target.dialect.name != "postgresql":
        raise CopyError(f"The target must be PostgreSQL (got {target.dialect.name}).")
    if target is not None and (source.url.host, source.url.port, source.url.database) == \
            (target.url.host, target.url.port, target.url.database):
        raise CopyError("Source and target are the same database.")


def _target_rows(conn: Connection) -> dict[str, int]:
    have = set(inspect(conn).get_table_names())
    return {t.name: conn.execute(select(func.count()).select_from(t)).scalar() for t in tables() if t.name in have}


def _check_storage(rows_by_table: dict, report: Report):
    """Read-only: every media row stored in Supabase still has its object in the bucket (nothing is uploaded)."""
    from .media_store import SUPABASE, StorageError, get_store
    keys = [r["stored_filename"] for name in ("media_attachments", "complaint_photos")
            for r in rows_by_table.get(name, []) if r.get("storage_backend") == SUPABASE]
    found, missing = 0, []
    try:
        store = get_store(SUPABASE)
        for k in keys:
            if store.size(k) is not None:
                found += 1
            else:
                missing.append(k)
    except StorageError as e:
        report.storage = {"checked": False, "error": str(e)}
        return
    report.storage = {"checked": True, "objects_referenced": len(keys), "present": found, "missing": missing}


def run(source: Engine, target: Engine | None, apply: bool = False, create_schema: bool = False,
        rls: bool = True, check_storage: bool = False, progress=print) -> Report:
    rep = Report(apply=apply, source=safe_url(source.url), target=safe_url(target.url) if target is not None else "")
    _check_engines(source, target)
    if apply and target is None:
        raise CopyError("--apply needs a target database.")

    # ---- 1. read the whole source in ONE consistent, read-only snapshot ----
    data: dict[str, list[dict]] = {}
    with source.connect() as sconn:
        with sconn.begin():
            # one snapshot for all tables; READ ONLY: MySQL refuses any write in it
            sconn.exec_driver_sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            rep.source_version = alembic_version(sconn)
            head = code_head()
            if rep.source_version != head:
                raise CopyError(f"The MySQL database is at migration {rep.source_version}, but this code expects "
                                f"{head}. Start the application once on MySQL first, then run again.")
            present = set(inspect(sconn).get_table_names())
            for t in tables():
                if t.name not in present:
                    raise CopyError(f"MySQL has no table {t.name}.")
                data[t.name] = read_rows(sconn, t)
                n, d = digest_rows(t, data[t.name])
                rep.tables[t.name] = {"source_rows": n, "source_sha256": d}
    progress(f"Source (MySQL, read-only): {rep.source} at migration {rep.source_version}")
    for name, info in rep.tables.items():
        progress(f"  {name:24} {info['source_rows']:>6} rows")
    if check_storage:
        _check_storage(data, rep)
        progress(f"Supabase Storage (read-only): {rep.storage}")

    if target is None:
        rep.notes.append("Target not contacted (--source-only).")
        rep.ok = True
        return rep

    # ---- 2. inspect the target ----
    with target.connect() as tconn:
        rep.target_version = alembic_version(tconn)
        existing = _target_rows(tconn)
    progress(f"Target (PostgreSQL): {rep.target} at migration {rep.target_version or 'none (empty database)'}")
    busy = {k: v for k, v in existing.items() if v and k not in SEEDED}
    if busy:
        raise CopyError("The PostgreSQL database already contains application data "
                        f"({', '.join(f'{k}={v}' for k, v in busy.items())}). It is never overwritten or merged. "
                        "Use an empty database.")
    if rep.target_version not in (None, rep.source_version):
        raise CopyError(f"The PostgreSQL schema is at migration {rep.target_version}, the MySQL one at "
                        f"{rep.source_version}. They must match.")
    if rep.target_version is None and existing:
        raise CopyError("The PostgreSQL database has some application tables but no migration version. "
                        "Use an empty database.")
    if not apply:
        rep.notes.append("DRY RUN: nothing was written." + (
            "" if rep.target_version else " The schema does not exist yet; --apply --create-schema would build it."))
        rep.ok = True
        return rep
    if rep.target_version is None and not create_schema:
        raise CopyError("The PostgreSQL database has no schema yet. Run again with --create-schema.")

    # ---- 3. import: ONE transaction, verified before commit ----
    with target.connect() as tconn:
        with tconn.begin() as tx:
            if rep.target_version is None:
                from alembic import command
                from ..bootstrap import alembic_config
                cfg = alembic_config()
                cfg.attributes["connection"] = tconn
                cfg.attributes["configure_logger"] = False
                command.upgrade(cfg, "head")
                if alembic_version(tconn) != rep.source_version:
                    raise CopyError("Building the PostgreSQL schema did not reach the same migration as MySQL.")
                progress(f"  schema built with the application's migrations (now at {rep.source_version})")
            for t in tables():
                rows = data[t.name]
                if t.name in SEEDED:
                    tconn.execute(t.delete())  # the fixed rows from migration 0001; replaced by the source's own
                for i in range(0, len(rows), BATCH):
                    tconn.execute(t.insert(), [_fix_types(t, r) for r in rows[i:i + BATCH]])
                progress(f"  imported {t.name:24} {len(rows):>6} rows")
            rep.sequences = reset_sequences(tconn)
            problems = []
            for t in tables():
                n, d = digest(tconn, t)
                rep.tables[t.name].update(target_rows=n, target_sha256=d)
                if (n, d) != (rep.tables[t.name]["source_rows"], rep.tables[t.name]["source_sha256"]):
                    problems.append(f"{t.name}: {n} rows / digest {d[:12]} vs source "
                                    f"{rep.tables[t.name]['source_rows']} rows / {rep.tables[t.name]['source_sha256'][:12]}")
            problems += check_sequences(tconn)
            if problems:
                tx.rollback()
                raise CopyError("Verification failed, everything was rolled back:\n  " + "\n  ".join(problems))
            if rls:
                rep.rls = enable_rls(tconn)
        rep.committed = True
    progress("  committed")

    # ---- 4. check again with a fresh connection ----
    problems = []
    with target.connect() as tconn:
        for t in tables():
            n, d = digest(tconn, t)
            if (n, d) != (rep.tables[t.name]["source_rows"], rep.tables[t.name]["source_sha256"]):
                problems.append(t.name)
        problems += check_sequences(tconn)
    if problems:
        rep.notes.append(f"Re-check after commit found differences: {problems}")
        raise CopyError(f"Re-check after commit found differences in: {', '.join(problems)}")
    rep.ok = True
    return rep


def write_report(rep: Report, logs_dir) -> str:
    logs_dir.mkdir(exist_ok=True)
    path = logs_dir / f"db-migration-{time.strftime('%Y%m%d-%H%M%S')}{'' if rep.apply else '-dryrun'}.json"
    path.write_text(rep.to_json(), encoding="utf-8")
    return str(path)

