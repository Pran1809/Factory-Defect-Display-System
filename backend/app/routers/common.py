"""Helpers shared by the administrator routers."""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import utcnow
from ..models import PUBLISHED, Administrator, Complaint, DefectivePart
from ..serializers import complaint_detail
from ..services.lifecycle import enforce_published_invariants
from ..services.realtime import hub


def err(status: int, code: str, message: str, **extra):
    raise HTTPException(status, detail={"code": code, "message": message, **extra})


def load_options():
    return (selectinload(Complaint.parts).selectinload(DefectivePart.translations),
            selectinload(Complaint.parts).selectinload(DefectivePart.hindi_translations),
            selectinload(Complaint.media), selectinload(Complaint.tafe_notifications))


def load(db: Session, complaint_id: int, lock: bool = False) -> Complaint:
    stmt = select(Complaint).where(Complaint.id == complaint_id).options(*load_options())
    if lock:
        stmt = stmt.with_for_update(of=Complaint)
    c = db.execute(stmt).scalar_one_or_none()
    if not c:
        err(404, "not_found", "Complaint not found.")
    return c


def load_part(db: Session, part_id: int, lock: bool = False) -> tuple[Complaint, DefectivePart]:
    """The complaint (fully loaded) and one of its parts."""
    owner = db.execute(select(DefectivePart.complaint_id).where(DefectivePart.id == part_id)).scalar_one_or_none()
    if owner is None:
        err(404, "not_found", "Defective part not found.")
    c = load(db, owner, lock=lock)
    part = next((p for p in c.parts if p.id == part_id), None)
    if part is None:
        err(404, "not_found", "Defective part not found.")
    return c, part


def touch(c: Complaint, admin: Administrator):
    c.updated_by_id = admin.id
    c.updated_at = utcnow()


def finish(db: Session, c: Complaint, admin: Administrator, affects_display: bool, extra: dict | None = None):
    """Commit, notify displays if needed and return the fresh complaint detail."""
    was_published = c.status_code == PUBLISHED
    auto_note = enforce_published_invariants(db, c, admin.id)
    db.commit()
    if affects_display or was_published or auto_note:
        hub.notify_changed()
    db.expire_all()
    out = complaint_detail(load(db, c.id))
    if auto_note:
        out["notice"] = auto_note
    if extra:
        out.update(extra)
    return out
