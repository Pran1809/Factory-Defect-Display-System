"""Defective parts of a complaint, and their Tamil / Hindi explanations (one set per part)."""
import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import PUBLISHED, SINGLE, Administrator, Complaint, DefectivePart, HindiTranslation, TamilTranslation
from ..schemas import ApproveHindiIn, ApproveIn, HindiIn, PartIn, PartUpdate, TamilIn
from ..security import require_admin
from ..services import storage
from ..services.lifecycle import (
    current_for, part_label, record_event, revoke_approval_if_changed, source_hash, text_of,
)
from ..services.translator import HINDI_CHARS, TAMIL_CHARS, TranslationError, translate_part
from ..config import get_settings
from ..services.auto_translate import auto_translate
from ..services.tafe_complaints import lock_fields
from .common import err, finish, load, load_part, touch

router = APIRouter(prefix="/api/admin", tags=["parts"])
log = logging.getLogger("parts")


# ---------------------------------------------------------------- parts

@router.post("/complaints/{complaint_id}/parts", status_code=201)
def add_part(complaint_id: int, body: PartIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    if c.complaint_type == SINGLE and c.parts:
        err(409, "single_part_only", "A Single-Part complaint has exactly one defective part. "
            "Change the complaint to Multiple-Part to add more.")
    order = max((p.sort_order for p in c.parts), default=-1) + 1
    part = DefectivePart(complaint_id=c.id, sort_order=order, **body.model_dump())
    c.parts.append(part)
    db.flush()
    touch(c, admin)
    record_event(db, c, "part_added", admin.id, note=part_label(c, part))
    warnings = auto_translate(db, c, [part], admin.id)
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED, extra={"warnings": warnings})


@router.put("/parts/{part_id}")
def update_part(part_id: int, body: PartUpdate, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Edits ONE part. Other parts, their media and their explanations are not touched."""
    c, part = load_part(db, part_id, lock=True)
    data = body.model_dump(exclude_unset=True)
    changed = [k for k, v in data.items() if getattr(part, k) != v]
    for k, v in data.items():
        setattr(part, k, v)
    if not changed:
        return finish(db, c, admin, affects_display=False)
    part.updated_at = utcnow()
    touch(c, admin)
    if part.sort_order == min(p.sort_order for p in c.parts):
        lock_fields(c, ["part." + k for k in changed])
    revoked = revoke_approval_if_changed(db, c, admin.id, parts=[part])
    record_event(db, c, "part_edited", admin.id, note=f"{part_label(c, part)}: " + ", ".join(changed))
    warnings = auto_translate(db, c, [part], admin.id)
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED,
                  extra={"tamil_approval_revoked": revoked and (bool(warnings) or not get_settings().auto_translate),
                         "warnings": warnings})


@router.delete("/parts/{part_id}")
def delete_part(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id, lock=True)
    if len(c.parts) <= 1:
        err(409, "last_part", "A complaint needs at least one defective part.")
    label = part_label(c, part)
    files = [(m.stored_filename, m.storage_backend) for m in c.media_for(part.id)]
    c.parts.remove(part)
    db.delete(part)
    db.flush()
    touch(c, admin)
    record_event(db, c, "part_removed", admin.id, note=label)
    out = finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    storage.delete_stored(files)  # only after the database change succeeded
    return out


# ---------------------------------------------------------------- explanations

def _generate(part_id: int, lang: str, db: Session, admin: Administrator):
    c, part = load_part(db, part_id)
    if not (part.description or "").strip():
        err(400, "no_source", "Enter the defect description first.")
    name = "Hindi" if lang == "hi" else "Tamil"
    try:
        result = translate_part(c, part, lang)
    except TranslationError as e:
        log.warning("%s translation failed for %s: %s", name, c.complaint_code, e.code)
        err(e.status, e.code, e.message, retryable=e.retryable)
    c, part = load_part(db, part_id, lock=True)
    h = source_hash(c, part)
    if lang == "hi":
        db.add(HindiTranslation(complaint_id=c.id, part_id=part.id, hindi_text=result.text, source="ai",
                                model_name=result.model, source_hash=h, is_approved=False, created_by_id=admin.id))
    else:
        db.add(TamilTranslation(complaint_id=c.id, part_id=part.id, tamil_text=result.text, source="ai",
                                model_name=result.model, source_hash=h, is_approved=False, created_by_id=admin.id))
    record_event(db, c, f"{'hindi' if lang == 'hi' else 'tamil'}_generated", admin.id,
                 note=f"{part_label(c, part)}: generated with {result.model}")
    db.flush()
    return finish(db, c, admin, affects_display=False, extra={"warnings": result.warnings})


def _save_text(db: Session, c: Complaint, part: DefectivePart, text: str, admin: Administrator, lang: str):
    """Save an edited explanation as a new version of this part's explanation."""
    text = text.replace("\r\n", "\n").strip()
    cur = current_for(part, lang)
    h = source_hash(c, part)
    if cur and text_of(cur) == text and cur.source_hash == h:
        return cur
    source = "ai_edited" if cur and cur.source in ("ai", "ai_edited") else "manual"
    model = cur.model_name if source == "ai_edited" else None
    if lang == "hi":
        t = HindiTranslation(complaint_id=c.id, part_id=part.id, hindi_text=text, source=source, model_name=model,
                             source_hash=h, is_approved=False, created_by_id=admin.id)
        event = "hindi_edited"
    else:
        t = TamilTranslation(complaint_id=c.id, part_id=part.id, tamil_text=text, source=source, model_name=model,
                             source_hash=h, is_approved=False, created_by_id=admin.id)
        event = "tamil_edited"
    (part.hindi_translations if lang == "hi" else part.translations).append(t)
    record_event(db, c, event, admin.id, note=part_label(c, part))
    db.flush()
    if get_settings().auto_approve_translations:
        script = HINDI_CHARS if lang == "hi" else TAMIL_CHARS
        if len(script.findall(text)) >= 10:   # a person wrote / checked it: approved as saved
            t.is_approved, t.approved_by_id, t.approved_at = True, admin.id, utcnow()
            record_event(db, c, f"{'hindi' if lang == 'hi' else 'tamil'}_approved", admin.id, note=part_label(c, part))
    return t


def _approve(db: Session, c: Complaint, part: DefectivePart, t, admin: Administrator, lang: str):
    name = "Hindi" if lang == "hi" else "Tamil"
    if not t or not text_of(t).strip():
        err(400, "empty", f"There is no {name} explanation to approve.")
    script = HINDI_CHARS if lang == "hi" else TAMIL_CHARS
    if len(script.findall(text_of(t))) < 10:
        err(400, f"not_{name.lower()}", f"The explanation does not look like {name} text. Please check it before approving.")
    if t.source_hash != source_hash(c, part):
        err(409, "stale", f"The English details changed after this {name} text was written. Review it and save again.")
    t.is_approved, t.approved_by_id, t.approved_at = True, admin.id, utcnow()
    t.revoked_at = t.revoked_reason = None
    touch(c, admin)
    record_event(db, c, f"{name.lower()}_approved", admin.id, note=part_label(c, part))


@router.post("/parts/{part_id}/translation/generate")
def generate_translation(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    return _generate(part_id, "ta", db, admin)


@router.put("/parts/{part_id}/translation")
def save_translation(part_id: int, body: TamilIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id, lock=True)
    if not body.tamil_text.strip():
        err(400, "empty", "The Tamil explanation is empty.")
    _save_text(db, c, part, body.tamil_text, admin, "ta")  # a draft does not change the display, so no touch
    return finish(db, c, admin, affects_display=False)


@router.post("/parts/{part_id}/translation/approve")
def approve_translation(part_id: int, body: ApproveIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id, lock=True)
    t = _save_text(db, c, part, body.tamil_text, admin, "ta") if body.tamil_text is not None else current_for(part, "ta")
    _approve(db, c, part, t, admin, "ta")
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)


@router.post("/parts/{part_id}/hindi/generate")
def generate_hindi(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    return _generate(part_id, "hi", db, admin)


@router.put("/parts/{part_id}/hindi")
def save_hindi(part_id: int, body: HindiIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id, lock=True)
    if not body.hindi_text.strip():
        err(400, "empty", "The Hindi translation is empty.")
    _save_text(db, c, part, body.hindi_text, admin, "hi")
    return finish(db, c, admin, affects_display=False)


@router.post("/parts/{part_id}/hindi/approve")
def approve_hindi(part_id: int, body: ApproveHindiIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id, lock=True)
    t = _save_text(db, c, part, body.hindi_text, admin, "hi") if body.hindi_text is not None else current_for(part, "hi")
    _approve(db, c, part, t, admin, "hi")
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
