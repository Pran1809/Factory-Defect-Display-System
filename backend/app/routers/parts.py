"""Defective parts of a complaint, and their Tamil / Hindi explanations (one set per part)."""
import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import PUBLISHED, SINGLE, Administrator, Complaint, DefectivePart, HindiTranslation, TamilTranslation
from ..schemas import (
    ApproveBothIn, ApproveHindiIn, ApproveIn, GenerateIn, HindiIn, PartIn, PartUpdate, TamilIn, TranslationModeIn,
)
from ..security import require_admin
from ..services import storage
from ..services.lifecycle import (
    current_for, part_label, record_event, hash_matches, revoke_approval_if_changed, upgrade_legacy_hashes, source_hash, text_of,
)
from ..services.translator import HINDI_CHARS, TAMIL_CHARS, ai_status
from ..config import get_settings
from ..services import translation_settings as modes
from ..services.auto_translate import NAMES, auto_translate, error_for, generate, is_protected, validate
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
    if changed:
        upgrade_legacy_hashes(c, [part])   # before the change: a background-field edit must not make them stale
    for k, v in data.items():
        setattr(part, k, v)
    if not changed:
        return finish(db, c, admin, affects_display=False)
    part.updated_at = utcnow()
    touch(c, admin)
    if c.group_key:
        if part.tafe_values:            # a TAFE defect of a grouped complaint: the sync keeps this person's values
            lock_fields(c, ["part." + k for k in changed], part)
    elif part.sort_order == min(p.sort_order for p in c.parts):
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
    if c.group_key and part.tafe_values:
        # a TAFE defect removed on purpose: its notifications must not come back with the next sync
        from ..models import TafeNotification
        from ..services.tafe_complaints import jdump, jload
        for n in db.query(TafeNotification).filter(TafeNotification.part_id == part.id):
            n.detail = jdump({**jload(n.detail, {}), "_dismissed": True})
            n.complaint_id = n.part_id = None
    c.parts.remove(part)
    db.delete(part)
    db.flush()
    touch(c, admin)
    record_event(db, c, "part_removed", admin.id, note=label)
    out = finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    storage.delete_stored(files)  # only after the database change succeeded
    return out


# ---------------------------------------------------------------- explanations

def _generate(part_id: int, langs: list[str], db: Session, admin: Administrator, confirm_replace: bool,
              single: bool):
    """Generate the given languages now (a person asked). A translation a person wrote or edited is replaced only
    with confirm_replace. In mode B the new text is approved when it passes every check."""
    c, part = load_part(db, part_id)
    if not (part.description or "").strip() or part.description.startswith("[Waiting"):
        err(400, "no_source", "Enter the defect description first.")
    status = ai_status()
    if not status["available"]:
        err(503, status["reason"], status["message"])
    protected = [NAMES[lg] for lg in langs if is_protected(current_for(part, lg))]
    if protected and not confirm_replace:
        err(409, "confirm_replace", " and ".join(protected) + " was written or edited by a person. "
            "Generating replaces it with a new AI version (the edited text stays in the history).",
            needs_confirmation=True, langs=[lg for lg in langs if is_protected(current_for(part, lg))])
    done = generate(db, c, [(part, lg) for lg in langs], admin.id, may_approve=modes.auto_approve(db),
                    automatic=False)
    if single:
        info = done[(part.id, langs[0])]
        if not info["ok"]:
            db.commit()   # keep the failure record (status "Failed", Retry) even though the request fails
            e = info["error"]
            err(e.status, e.code, e.message, retryable=e.retryable)
    results = {lg: ({"ok": True, "approved": i["approved"], "problems": i["problems"]} if i["ok"] else
                    {"ok": False, "message": i["error"].message, "retryable": i["error"].retryable})
               for (pid, lg), i in done.items()}
    return finish(db, c, admin, affects_display=any(r.get("approved") for r in results.values()),
                  extra={"warnings": [i["warning"] for i in done.values() if i.get("warning")], "results": results})


def _save_text(db: Session, c: Complaint, part: DefectivePart, text: str, admin: Administrator, lang: str):
    """Save an edited explanation as a new version of this part's explanation."""
    text = text.replace("\r\n", "\n").strip()
    cur = current_for(part, lang)
    h = source_hash(c, part)
    if cur and text_of(cur) == text and hash_matches(cur.source_hash, c, part):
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
    if modes.auto_approve(db) and not validate(c, part, lang, text):   # mode B: approved only if every check passes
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
    if not hash_matches(t.source_hash, c, part):
        err(409, "stale", f"The English details changed after this {name} text was written. Review it and save again.")
    t.is_approved, t.approved_by_id, t.approved_at = True, admin.id, utcnow()
    t.revoked_at = t.revoked_reason = None
    touch(c, admin)
    record_event(db, c, f"{name.lower()}_approved", admin.id, note=part_label(c, part))


@router.post("/parts/{part_id}/translation/generate")
def generate_translation(part_id: int, confirm_replace: bool = False, db: Session = Depends(get_db),
                         admin=Depends(require_admin)):
    return _generate(part_id, ["ta"], db, admin, confirm_replace, single=True)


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
def generate_hindi(part_id: int, confirm_replace: bool = False, db: Session = Depends(get_db),
                   admin=Depends(require_admin)):
    return _generate(part_id, ["hi"], db, admin, confirm_replace, single=True)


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


# ---------------------------------------------------------------- both languages, history, mode, retry

@router.post("/parts/{part_id}/translations/generate")
def generate_both(part_id: int, body: GenerateIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Regenerate Hindi and/or Tamil. One failing language does not stop the other (see 'results')."""
    return _generate(part_id, list(dict.fromkeys(body.langs)), db, admin, body.confirm_replace, single=False)


@router.post("/parts/{part_id}/translations/approve")
def approve_both(part_id: int, body: ApproveBothIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Approve Hindi and Tamil together: both pass the approval rules, or neither is approved."""
    c, part = load_part(db, part_id, lock=True)
    for lang, text in (("hi", body.hindi_text), ("ta", body.tamil_text)):
        t = _save_text(db, c, part, text, admin, lang) if text is not None else current_for(part, lang)
        _approve(db, c, part, t, admin, lang)
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)


@router.get("/parts/{part_id}/translations/history")
def translation_history(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Every Hindi and Tamil version of this part (who wrote / approved it, when) and the related events."""
    from ..models import PublicationEvent
    c, part = load_part(db, part_id)
    names = {a.id: a.username for a in db.query(Administrator).all()}
    iso = lambda d: d.isoformat() + "Z" if d else None   # noqa: E731
    versions = []
    for lang in ("hi", "ta"):
        for t in (part.hindi_translations if lang == "hi" else part.translations):
            versions.append({
                "id": t.id, "lang": lang, "text": text_of(t), "source": t.source, "model": t.model_name,
                "created_at": iso(t.created_at), "created_by": names.get(t.created_by_id) or "automatic",
                "approved": t.is_approved, "approved_at": iso(t.approved_at),
                "approved_by": (names.get(t.approved_by_id) or "automatic") if t.approved_at else None,
                "revoked_at": iso(t.revoked_at), "revoked_reason": t.revoked_reason,
                "matches_current_english": hash_matches(t.source_hash, c, part)})
    versions.sort(key=lambda v: (v["created_at"] or "", v["id"]), reverse=True)
    label = part_label(c, part)
    events = [{"action": e.action, "note": e.note, "at": iso(e.created_at), "by": names.get(e.admin_id) or "automatic"}
              for e in db.query(PublicationEvent).filter(PublicationEvent.complaint_id == c.id)
              .order_by(PublicationEvent.id.desc()).all()
              if e.action.startswith(("hindi_", "tamil_")) and label in (e.note or "")]
    return {"part_id": part.id, "original_english": part.description, "versions": versions, "events": events}


@router.get("/settings/translation")
def get_translation_mode(db: Session = Depends(get_db), admin=Depends(require_admin)):
    return modes.describe(db)


@router.put("/settings/translation")
def put_translation_mode(body: TranslationModeIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    old = modes.get_mode(db)
    modes.set_mode(db, body.mode, admin.id)
    db.commit()
    log.info("translation mode changed by admin %s: %s -> %s", admin.id, old, body.mode)
    return modes.describe(db)


@router.post("/translations/retry-failed")
def retry_failed(limit: int = 20, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Retry the Hindi / Tamil translations that failed for the current English (at most `limit` parts)."""
    status = ai_status()
    if not status["available"]:
        err(503, status["reason"], status["message"])
    ids = [i for (i,) in db.query(DefectivePart.id).filter(DefectivePart.translation_errors.isnot(None))
           .order_by(DefectivePart.id).limit(max(1, min(limit, 50))).all()]
    retried = fixed = 0
    still = []
    for pid in ids:
        c, part = load_part(db, pid)
        langs = [lg for lg in ("hi", "ta") if error_for(c, part, lg) and not is_protected(current_for(part, lg))]
        if not langs:
            continue
        done = generate(db, c, [(part, lg) for lg in langs], admin.id, may_approve=modes.auto_approve(db),
                        automatic=False)
        db.commit()
        retried += len(done)
        fixed += sum(1 for i in done.values() if i["ok"])
        still += [i["warning"] for i in done.values() if not i["ok"]]
    return {"retried": retried, "succeeded": fixed, "failed": retried - fixed, "messages": still[:20]}
