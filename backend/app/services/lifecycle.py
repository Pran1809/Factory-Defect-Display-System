"""Complaint lifecycle rules: IDs, translation validity, publish checks and status changes."""
import hashlib
import json
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import (
    ARCHIVED, DRAFT, PUBLISHED, UNPUBLISHED,
    Complaint, ComplaintSequence, DefectivePart, PublicationEvent,
)

log = logging.getLogger("lifecycle")

# A translation is written from the part's description and the complaint's customer requirements; the other
# details (plant, part number, material, quantities, category, ...) are sent to Claude only as background it must
# not copy. So only those two texts decide whether a translation still matches its English (source_hash).
# Translations stored before 16/12/2026 carry the older hash over many more fields (legacy_source_hash); they stay
# valid while it still matches, and are moved to the new hash just before an edit (upgrade_legacy_hashes), so an
# edit of a background field never makes them stale.
HASH_VERSION = "text-v2"
HASH_ALWAYS = 10  # legacy hash: the first ten values are always counted; the trailing ones only when filled in


def next_complaint_code(db: Session, year: int) -> str:
    """Allocate the next CMP-YYYY-NNNN code. The row lock makes it safe under concurrency."""
    stmt = select(ComplaintSequence).where(ComplaintSequence.year == year).with_for_update()
    seq = db.execute(stmt).scalar_one_or_none()
    if seq is None:
        try:
            with db.begin_nested():
                db.add(ComplaintSequence(year=year, last_number=0))
        except IntegrityError:
            pass  # created by a concurrent request
        seq = db.execute(stmt).scalar_one()
    seq.last_number += 1
    return f"CMP-{year}-{seq.last_number:04d}"


def source_hash(c: Complaint, part: DefectivePart) -> str:
    """Fingerprint of the English a translation is written from: the defect description, plus the complaint's
    STORED customer requirements. Requirements are no longer shown or edited (21/12/2026), but older translations
    were written from description + requirements, so the stored value stays in the fingerprint: their translations
    keep matching and stay on the TV, and no new AI translation is triggered. For a complaint without requirements
    (every new one) the value is empty, exactly as before."""
    values = [HASH_VERSION, str(part.description or "").strip(), str(getattr(c, "customer_requirements", None) or "").strip()]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def legacy_source_hash(c: Complaint, part: DefectivePart) -> str:
    """The fingerprint used before 16/12/2026 (also over background fields). Only read, never written.
    (Its second value is the stored customer requirements, kept for exactly this reason.)"""
    values = [str(v or "").strip() for v in (
        part.description, getattr(c, "customer_requirements", None), c.part_name, c.part_number, c.drawing_number, c.batch_number,
        c.material, part.defect_category, c.quantity_supplied, part.quantity_rejected,
        c.machine_number, part.part_number)]
    while len(values) > HASH_ALWAYS and not values[-1]:
        values.pop()
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


LANGS = ("ta", "hi")  # ta = Tamil (default), hi = Hindi


def rows_of(part: DefectivePart, lang: str):
    return part.hindi_translations if lang == "hi" else part.translations


def text_of(t) -> str:
    return t.hindi_text if hasattr(t, "hindi_text") else t.tamil_text


def current_for(part: DefectivePart, lang: str = "ta"):
    rows = rows_of(part, lang)
    return rows[-1] if rows else None


def hash_matches(stored: str | None, c: Complaint, part: DefectivePart) -> bool:
    """True when a stored fingerprint (new or legacy format) matches the part's current English."""
    return bool(stored) and stored in (source_hash(c, part), legacy_source_hash(c, part))


def upgrade_legacy_hashes(c: Complaint, parts=None) -> int:
    """Call BEFORE changing a complaint or part: translations and failure records whose legacy fingerprint still
    matches get the new one, so changing a background field (material, quantities, ...) does not make them stale.
    Returns how many were moved. Writes nothing else."""
    moved = 0
    for part in (c.parts if parts is None else parts):
        old, new = legacy_source_hash(c, part), source_hash(c, part)
        for t in [*part.translations, *part.hindi_translations]:
            if t.source_hash == old:
                t.source_hash = new
                moved += 1
        try:
            errs = json.loads(part.translation_errors or "{}") or {}
        except ValueError:
            errs = {}
        if any(isinstance(e, dict) and e.get("hash") == old for e in errs.values()):
            for e in errs.values():
                if isinstance(e, dict) and e.get("hash") == old:
                    e["hash"] = new
            part.translation_errors = json.dumps(errs, ensure_ascii=False)
    return moved


def translation_state(c: Complaint, part: DefectivePart, lang: str = "ta") -> str:
    """none | draft | approved | stale (approved text no longer matches the English)."""
    t = current_for(part, lang)
    if not t or not text_of(t).strip():
        return "none"
    if not hash_matches(t.source_hash, c, part):
        return "stale"
    return "approved" if t.is_approved else "draft"


def approved_translation(c: Complaint, part: DefectivePart, lang: str = "ta"):
    """Latest approved text that still matches the English. This is what the TV shows."""
    for t in reversed(rows_of(part, lang)):
        if t.is_approved and hash_matches(t.source_hash, c, part) and text_of(t).strip():
            return t
    return None


def overall_state(c: Complaint, lang: str = "ta") -> str:
    """One state for the whole complaint: none | draft | approved | stale | partial."""
    states = [translation_state(c, p, lang) for p in c.parts]
    if not states or all(x == "none" for x in states):
        return "none"
    if all(x == "approved" for x in states):
        return "approved"
    if "stale" in states:
        return "stale"
    if any(x == "approved" for x in states) or "none" in states:
        return "partial"
    return "draft"


def _content_problems(c: Complaint) -> list[str]:
    if not c.parts:
        return ["Add at least one defective part."]
    problems = []
    for i, p in enumerate(c.parts, 1):
        if not (p.description or "").strip():
            problems.append(f"Part {i}: the defect description is required.")
        elif p.description.startswith("[Waiting for TAFE details]"):
            problems.append(f"Part {i}: the defect description has not come from TAFE Channel yet. "
                            "Type it, or run the TAFE sync again.")
    return problems  # photographs, videos and translations are optional


def publish_blockers(c: Complaint) -> list[str]:
    """Rules for the Publish action. Media and translations are optional: the TV shows the English
    details, and adds Hindi / Tamil only when approved and media only when it exists."""
    problems = _content_problems(c)
    if c.status_code == ARCHIVED:
        problems.append("Restore the complaint from the archive first.")
    return problems


def display_blockers(c: Complaint) -> list[str]:
    """Rules a published complaint must keep meeting."""
    return _content_problems(c)


def record_event(db: Session, c: Complaint, action: str, admin_id: int | None,
                 from_status: str | None = None, to_status: str | None = None, note: str | None = None):
    db.add(PublicationEvent(complaint_id=c.id, action=action, from_status=from_status,
                            to_status=to_status, note=note, admin_id=admin_id))


def change_status(db: Session, c: Complaint, new_status: str, admin_id: int | None, action: str,
                  note: str | None = None) -> None:
    old, now = c.status_code, utcnow()
    c.status_code = new_status
    if new_status == PUBLISHED:
        c.published_at = now
        if c.source == "tafe":         # TAFE complaints leave the TV after TAFE_EXPIRY_DAYS (0: never)
            from datetime import timedelta
            from ..config import get_settings
            days = get_settings().tafe_expiry_days
            c.expires_at = now + timedelta(days=days) if days else None
    elif new_status == UNPUBLISHED:
        c.unpublished_at = now
    elif new_status == ARCHIVED:
        c.archived_at = now
    c.updated_by_id = admin_id
    record_event(db, c, action, admin_id, old, new_status, note)
    log.info("complaint %s: %s %s -> %s %s", c.complaint_code, action, old, new_status, note or "")


def enforce_published_invariants(db: Session, c: Complaint, admin_id: int | None) -> str | None:
    """A published complaint that no longer meets the rules is taken off the display."""
    if c.status_code != PUBLISHED:
        return None
    problems = display_blockers(c)
    if not problems:
        return None
    note = "Removed from display automatically: " + " ".join(problems)
    change_status(db, c, UNPUBLISHED, admin_id, "auto_unpublished", note[:500])
    return note


def revoke_approval_if_changed(db: Session, c: Complaint, admin_id: int | None, parts=None) -> bool:
    """Withdraw approvals whose English source changed. Only the given parts are checked (default: all)."""
    changed = False
    for part in (c.parts if parts is None else parts):
        for lang in LANGS:
            t = current_for(part, lang)
            if t and t.is_approved and not hash_matches(t.source_hash, c, part):
                t.is_approved = False
                t.revoked_at = utcnow()
                t.revoked_reason = "English complaint details were edited"
                name = "Hindi" if lang == "hi" else "Tamil"
                record_event(db, c, "tamil_approval_revoked" if lang == "ta" else "hindi_approval_revoked",
                             admin_id, note=f"{name}: {t.revoked_reason} ({part_label(c, part)})")
                changed = True
    return changed


def part_label(c: Complaint, part: DefectivePart) -> str:
    n = next((i for i, p in enumerate(c.parts, 1) if p.id == part.id), 0)
    return f"Part {n}" + (f", {part.part_number}" if part.part_number else "")


STATUS_ROWS = [
    (DRAFT, "Draft", False),
    (PUBLISHED, "Published", True),
    (UNPUBLISHED, "Unpublished", False),
    (ARCHIVED, "Archived", False),
]
