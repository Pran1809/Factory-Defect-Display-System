"""Copy photos and videos that are still in the local upload folder into the Supabase bucket.

Safe by design:
  * local files are only READ: never moved, changed or deleted
  * each object goes to the same path it has locally (complaint_<id>/<name>.<ext>), so the folder layout and
    every database relationship (complaint, part, CORRECT / INCORRECT, original filename) stay exactly as they are
  * a row is marked storage_backend='supabase' only AFTER the uploaded object was downloaded again and its
    SHA-256 matched the local file (and the checksum recorded at upload time)
  * resumable and safe to rerun: rows already marked are skipped; an object that is already in the bucket with
    the right content (for example from an interrupted run) is verified and marked, never uploaded twice;
    a different object at the same path is reported as a conflict and never overwritten
  * a dry run (the default) only reads
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select, update

from ..models import ComplaintPhoto, MediaAttachment
from .media_store import LOCAL, SUPABASE, StorageError, get_store

TABLES = (("media", MediaAttachment), ("photo", ComplaintPhoto))
PROBLEMS = {"bad_path", "missing_local", "local_changed", "storage_error", "conflict", "verify_failed", "row_gone"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Report:
    apply: bool
    log_path: Path | None = None
    results: list[dict] = field(default_factory=list)
    stopped: bool = False

    def add(self, row: dict, status: str, detail: str = "") -> dict:
        entry = {**row, "status": status, "detail": detail, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.results.append(entry)
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.results:
            out[r["status"]] = out.get(r["status"], 0) + 1
        return out

    @property
    def problems(self) -> int:
        return sum(r["status"] in PROBLEMS for r in self.results)


def _rows(session_factory, limit):
    """Rows still pointing at the local folder, oldest first (a plain snapshot: no session is held open)."""
    out = []
    with session_factory() as db:
        for table, model in TABLES:
            for m in db.execute(select(model).where(model.storage_backend == LOCAL).order_by(model.id)).scalars():
                out.append({"table": table, "id": m.id, "complaint_id": m.complaint_id,
                            "part_id": getattr(m, "part_id", None),
                            "label": getattr(m, "label", None) or getattr(m, "classification", None),
                            "path": m.stored_filename, "original_filename": m.original_filename,
                            "mime_type": m.mime_type, "size_bytes": m.size_bytes, "sha256": m.sha256})
    return out[:limit] if limit else out


def _verify_remote(remote, key: str, size: int, sha: str) -> bool:
    tmp = Path(tempfile.gettempdir()) / f"defect-display-verify-{uuid.uuid4().hex}"
    try:
        got = remote.fetch_to(key, tmp, size + 1)
        return got == size and sha256_of(tmp) == sha
    finally:
        tmp.unlink(missing_ok=True)


def _one(session_factory, local, remote, row: dict, apply: bool, report: Report) -> dict:
    model = dict(TABLES)[row["table"]]
    key = row["path"]
    try:
        path = local.path(key)
    except StorageError:
        return report.add(row, "bad_path", "the stored path points outside the upload folder")
    if not path.is_file():
        return report.add(row, "missing_local", f"not found: {path}")
    size = path.stat().st_size
    sha = sha256_of(path)
    if size != row["size_bytes"] or (row["sha256"] and sha != row["sha256"]):
        return report.add(row, "local_changed", "the local file differs from what was recorded at upload; left alone")
    row = {**row, "local_sha256": sha}

    try:
        there = remote.size(key)
    except StorageError as e:
        return report.add(row, "storage_error", str(e))
    if there is not None and there not in (-1, size):
        return report.add(row, "conflict", f"a different object ({there} bytes) is already at this path; not overwritten")
    if not apply:
        return report.add(row, "would_upload" if there is None else "would_verify")

    uploaded = False
    try:
        if there is None:
            remote.put(key, path, row["mime_type"])
            uploaded = True
        if not _verify_remote(remote, key, size, sha):
            if uploaded:
                remote.remove([key])
            return report.add(row, "verify_failed" if uploaded else "conflict",
                              "the copy in the bucket does not match the local file; record not changed")
    except (StorageError, FileNotFoundError) as e:
        if uploaded:
            remote.remove([key])
        return report.add(row, "storage_error", str(e) if isinstance(e, StorageError) else "object vanished after upload")

    with session_factory() as db:
        done = db.execute(update(model).where(model.id == row["id"], model.storage_backend == LOCAL,
                                              model.stored_filename == key)
                          .values(storage_backend=SUPABASE)).rowcount
        db.commit()
    if not done:
        if uploaded:
            remote.remove([key])
        return report.add(row, "row_gone", "the record was deleted or changed during the migration")
    return report.add(row, "migrated" if uploaded else "verified_existing")


def migrate(session_factory, apply: bool = False, limit: int | None = None, log_path: Path | None = None,
            check_bucket: bool = True, progress=None, stop_on_problem: bool = False) -> Report:
    """Migrate (apply=True) or only inspect (dry run) every row whose file is still local."""
    report = Report(apply=apply, log_path=log_path)
    local = get_store(LOCAL)
    remote = get_store(SUPABASE) if (apply or check_bucket) else None
    for row in _rows(session_factory, limit):
        if remote is None:  # dry run without contacting the bucket: local checks only
            entry = _local_only(local, row, report)
        else:
            entry = _one(session_factory, local, remote, row, apply, report)
        if progress:
            progress(entry)
        if stop_on_problem and entry["status"] in PROBLEMS:
            report.stopped = True
            break
    return report


def _local_only(local, row, report):
    try:
        path = local.path(row["path"])
    except StorageError:
        return report.add(row, "bad_path", "the stored path points outside the upload folder")
    if not path.is_file():
        return report.add(row, "missing_local", f"not found: {path}")
    if path.stat().st_size != row["size_bytes"] or (row["sha256"] and sha256_of(path) != row["sha256"]):
        return report.add(row, "local_changed", "the local file differs from what was recorded at upload")
    return report.add(row, "would_upload", "bucket not checked")


def orphan_files(session_factory) -> list[str]:
    """Files in the upload folder that no record refers to (reported only; never uploaded or deleted)."""
    from ..config import get_settings
    base = get_settings().upload_path
    if not base.exists():
        return []
    with session_factory() as db:
        known = set()
        for _, model in TABLES:
            known.update(db.execute(select(model.stored_filename)).scalars())
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*")
                  if p.is_file() and not p.relative_to(base).as_posix().startswith(".")
                  and p.relative_to(base).as_posix() not in known)
