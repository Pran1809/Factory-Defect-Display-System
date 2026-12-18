"""Administrator complaint management: list, create, edit, lifecycle. Parts, media and translations live in
parts.py and media.py."""
import logging
from datetime import date, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import (
    ARCHIVED, DRAFT, MULTIPLE, PUBLISHED, SINGLE, UNPUBLISHED,
    Complaint, DefectivePart, HindiTranslation, MediaAttachment, TafeNotification, TamilTranslation,
)
from ..services.auto_translate import auto_translate
from ..services.tafe_complaints import COMPLAINT_FIELDS, ai_process, keep_mine, lock_fields, use_tafe_value
from ..schemas import ComplaintIn, ComplaintUpdate
from ..security import require_admin
from ..serializers import complaint_detail, complaint_summary, event_json
from ..services import storage
from ..services.translator import ai_status
from .media import direct_uploads_on
from ..services.lifecycle import (
    change_status, next_complaint_code, publish_blockers, record_event, revoke_approval_if_changed, upgrade_legacy_hashes,
)
from ..services.realtime import hub
from .common import err, finish, load, load_options, touch

router = APIRouter(prefix="/api/admin", tags=["admin"])
log = logging.getLogger("complaints")


# ---------------------------------------------------------------- dashboard

@router.get("/stats")
def stats(db: Session = Depends(get_db), admin=Depends(require_admin)):
    rows = dict(db.execute(select(Complaint.status_code, func.count()).group_by(Complaint.status_code)).all())
    return {"total": sum(rows.values()), "published": rows.get(PUBLISHED, 0),
            "pending": rows.get(DRAFT, 0) + rows.get(UNPUBLISHED, 0), "archived": rows.get(ARCHIVED, 0)}


@router.get("/defect-categories")
def defect_categories(db: Session = Depends(get_db), admin=Depends(require_admin)):
    rows = db.execute(select(DefectivePart.defect_category).where(DefectivePart.defect_category.is_not(None))
                      .distinct().order_by(DefectivePart.defect_category)).scalars().all()
    return [r for r in rows if r]


@router.get("/plants")
def plants(db: Session = Depends(get_db), admin=Depends(require_admin)):
    rows = db.execute(select(Complaint.plant).where(Complaint.plant.is_not(None)).distinct()
                      .order_by(Complaint.plant)).scalars().all()
    return [r for r in rows if r]


@router.get("/upload-limits")
def upload_limits(admin=Depends(require_admin)):
    """What the upload screens enforce on the browser side. The server enforces the same limits again."""
    s = get_settings()
    return {"max_image_mb": s.max_upload_mb, "max_video_mb": s.max_video_mb,
            "max_images_per_part": s.max_images_per_part, "max_videos_per_part": s.max_videos_per_part,
            "image_types": ["image/jpeg", "image/png", "image/webp"], "video_types": ["video/mp4", "video/webm"],
            "tv_video_max_hold_seconds": s.tv_video_max_hold_seconds,
            # true: the browser uploads straight to the Supabase bucket with a one-time link (no secret involved)
            "direct_upload": direct_uploads_on()}


@router.get("/ai-status")
def ai_translation_status(db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Whether the Generate buttons can be used, and the translation mode. Never returns the API key."""
    from ..services import translation_settings as modes
    m = modes.describe(db)
    return {**ai_status(), "auto_translate": m["auto_generate"], "auto_approve": m["auto_approve"], "mode": m["mode"]}


SORTS = {"updated": Complaint.updated_at.desc(), "created": Complaint.created_at.desc(),
         "code": Complaint.complaint_code.desc(), "inspection": Complaint.inspection_date.desc()}


@router.get("/complaints")
def list_complaints(
    q: str | None = Query(None, max_length=200), status: str | None = None, category: str | None = None,
    plant: str | None = None, date_from: date | None = None, date_to: date | None = None, sort: str = "updated",
    source: str | None = None, needs_photos: bool = False, conflicts: bool = False, auto_approved: bool = False,
    page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db), admin=Depends(require_admin),
):
    stmt = select(Complaint)
    if q and q.strip():
        like = f"%{q.strip()}%"
        in_parts = exists().where(DefectivePart.complaint_id == Complaint.id).where(or_(
            DefectivePart.part_number.ilike(like), DefectivePart.defect_category.ilike(like),
            DefectivePart.description.ilike(like)))
        stmt = stmt.where(or_(Complaint.complaint_code.ilike(like), Complaint.plant.ilike(like),
                              Complaint.notification_no.ilike(like),
                              Complaint.customer_name.ilike(like), Complaint.part_name.ilike(like),
                              Complaint.part_number.ilike(like), Complaint.batch_number.ilike(like),
                              Complaint.drawing_number.ilike(like), Complaint.machine_number.ilike(like), in_parts,
                              # every TAFE notification counted in the complaint (grouped complaints have several)
                              exists().where(TafeNotification.complaint_id == Complaint.id)
                              .where(TafeNotification.notification_no.ilike(like))))
    if status == "pending":
        stmt = stmt.where(Complaint.status_code.in_([DRAFT, UNPUBLISHED]))
    elif status == "active":
        stmt = stmt.where(Complaint.status_code != ARCHIVED)
    elif status in (DRAFT, PUBLISHED, UNPUBLISHED, ARCHIVED):
        stmt = stmt.where(Complaint.status_code == status)
    if category:
        stmt = stmt.where(exists().where(DefectivePart.complaint_id == Complaint.id)
                          .where(DefectivePart.defect_category == category))
    if plant:
        stmt = stmt.where(Complaint.plant == plant)
    if source in ("tafe", "manual"):
        stmt = stmt.where(Complaint.source == source)
    if needs_photos:
        stmt = stmt.where(~exists().where(MediaAttachment.complaint_id == Complaint.id)
                          .where(MediaAttachment.media_type == "image"))
    if conflicts:
        stmt = stmt.where(Complaint.tafe_conflicts.is_not(None))
    if auto_approved:
        stmt = stmt.where(or_(
            exists().where(TamilTranslation.complaint_id == Complaint.id).where(TamilTranslation.is_approved.is_(True))
            .where(TamilTranslation.approved_by_id.is_(None)).where(TamilTranslation.source == "ai"),
            exists().where(HindiTranslation.complaint_id == Complaint.id).where(HindiTranslation.is_approved.is_(True))
            .where(HindiTranslation.approved_by_id.is_(None)).where(HindiTranslation.source == "ai")))
    if date_from:
        stmt = stmt.where(Complaint.inspection_date >= date_from)
    if date_to:
        stmt = stmt.where(Complaint.inspection_date <= date_to)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    stmt = (stmt.options(*load_options())
            .order_by(SORTS.get(sort, SORTS["updated"]), Complaint.id.desc())
            .offset((page - 1) * page_size).limit(page_size))
    items = db.execute(stmt).scalars().all()
    return {"items": [complaint_summary(c) for c in items], "total": total, "page": page, "page_size": page_size}


# ---------------------------------------------------------------- CRUD

@router.post("/complaints", status_code=201)
def create_complaint(body: ComplaintIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = Complaint(complaint_type=body.complaint_type, plant=body.plant, material=body.material,
                  inspection_date=body.inspection_date, quantity_supplied=body.quantity_supplied,
                  customer_requirements=body.customer_requirements,
                  status_code=DRAFT, created_by_id=admin.id, updated_by_id=admin.id)
    c.complaint_code = next_complaint_code(db, datetime.now().year)
    c.parts = [DefectivePart(sort_order=i, **p.model_dump()) for i, p in enumerate(body.parts)]
    db.add(c)
    db.flush()
    record_event(db, c, "created", admin.id, None, DRAFT,
                 note=f"{'Multiple-Part' if c.complaint_type == MULTIPLE else 'Single-Part'} complaint, {len(c.parts)} part(s), {c.plant}")
    warnings = auto_translate(db, c, None, admin.id)
    db.commit()
    log.info("created complaint %s (%s, %d parts)", c.complaint_code, c.complaint_type, len(body.parts))
    return {**complaint_detail(load(db, c.id)), "warnings": warnings}


@router.get("/complaints/{complaint_id}")
def get_complaint(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    return complaint_detail(load(db, complaint_id))


@router.put("/complaints/{complaint_id}")
def update_complaint(complaint_id: int, body: ComplaintUpdate, db: Session = Depends(get_db),
                     admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    data = body.model_dump(exclude_unset=True)
    if "plant" in data and data["plant"] is None and c.plant is not None:
        err(422, "validation_error", "Plant is required.", fields={"plant": "Plant is required."})
    if data.get("complaint_type") is None:
        data.pop("complaint_type", None)
    if data.get("complaint_type") == SINGLE and len(c.parts) > 1:
        err(409, "too_many_parts", "Remove the extra defective parts first. A Single-Part complaint has exactly one.",
            fields={"complaint_type": "Remove the extra parts first."})
    changed = [k for k, v in data.items() if getattr(c, k) != v]
    if changed:
        upgrade_legacy_hashes(c)   # before the change: a background-field edit must not make translations stale
    for k, v in data.items():
        setattr(c, k, v)
    if not changed:
        return complaint_detail(c)
    touch(c, admin)
    lock_fields(c, [k for k in changed if k in COMPLAINT_FIELDS])
    # material and customer requirements are part of what the explanations were written from
    revoked = revoke_approval_if_changed(db, c, admin.id)
    record_event(db, c, "edited", admin.id, note=("Changed: " + ", ".join(changed))[:500])
    warnings = auto_translate(db, c, None, admin.id)   # only parts whose English changed are translated
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED,
                  extra={"tamil_approval_revoked": revoked, "warnings": warnings})


@router.delete("/complaints/{complaint_id}")
def delete_complaint(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    files = [(m.stored_filename, m.storage_backend) for m in c.media] + [(p.stored_filename, p.storage_backend) for p in c.photos]
    was_published, code = c.status_code == PUBLISHED, c.complaint_code
    if c.source == "tafe" and c.tafe_notifications:
        # deleted on purpose: the next TAFE sync must not create it again (every notification counted in it)
        from ..services.tafe_complaints import jdump, jload
        for n in c.tafe_notifications if c.group_key else [c.tafe_notification]:
            if n is not None:
                n.detail = jdump({**jload(n.detail, {}), "_dismissed": True})
    db.delete(c)
    db.commit()
    storage.delete_stored(files)
    if was_published:
        hub.notify_changed()
    log.info("deleted complaint %s by %s", code, admin.username)
    return {"ok": True}


@router.get("/complaints/{complaint_id}/history")
def history(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id)
    return [event_json(e) for e in reversed(c.events)]


# ---------------------------------------------------------------- lifecycle

@router.post("/complaints/{complaint_id}/publish")
def publish(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    problems = publish_blockers(c)
    if problems:
        err(409, "not_publishable", "This complaint cannot be published yet.", blockers=problems)
    if c.status_code != PUBLISHED:
        change_status(db, c, PUBLISHED, admin.id, "published")
    return finish(db, c, admin, affects_display=True)


@router.post("/complaints/{complaint_id}/unpublish")
def unpublish(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    if c.status_code != PUBLISHED:
        err(409, "not_published", "This complaint is not published.")
    change_status(db, c, UNPUBLISHED, admin.id, "unpublished")
    return finish(db, c, admin, affects_display=True)


@router.post("/complaints/{complaint_id}/archive")
def archive(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    if c.status_code == ARCHIVED:
        err(409, "already_archived", "This complaint is already archived.")
    was_published = c.status_code == PUBLISHED
    change_status(db, c, ARCHIVED, admin.id, "archived")
    return finish(db, c, admin, affects_display=was_published)


@router.post("/complaints/{complaint_id}/restore")
def restore(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = load(db, complaint_id, lock=True)
    if c.status_code != ARCHIVED:
        err(409, "not_archived", "Only archived complaints can be restored.")
    change_status(db, c, UNPUBLISHED, admin.id, "restored")
    return finish(db, c, admin, affects_display=False)


# ---------------------------------------------------------------- TAFE Channel link

class TafeFieldIn(BaseModel):
    field: str = Field(min_length=1, max_length=60)


def _tafe_complaint(db: Session, complaint_id: int) -> Complaint:
    c = load(db, complaint_id, lock=True)
    if c.source != "tafe":
        err(409, "not_from_tafe", "This complaint was not created from TAFE Channel.")
    return c


@router.post("/complaints/{complaint_id}/tafe/use-tafe")
def tafe_use_value(complaint_id: int, body: TafeFieldIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Put TAFE's value back into a field (and unlock it, so later syncs update it again)."""
    c = _tafe_complaint(db, complaint_id)
    try:
        use_tafe_value(db, c, body.field, admin.id)
    except KeyError:
        err(404, "unknown_field", "TAFE has no value for this field.")
    touch(c, admin)
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)


@router.post("/complaints/{complaint_id}/tafe/keep-mine")
def tafe_keep_mine(complaint_id: int, body: TafeFieldIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c = _tafe_complaint(db, complaint_id)
    keep_mine(db, c, body.field, admin.id)
    return finish(db, c, admin, affects_display=False)


@router.post("/complaints/{complaint_id}/tafe/ai")
def tafe_ai_now(complaint_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Tidy the TAFE text with AI again and draft Hindi and Tamil now."""
    c = _tafe_complaint(db, complaint_id)
    from ..services.tafe_complaints import PENDING_DESC, is_grouped, locked, part_vals, pkey, save_part_vals, tafe_parts
    if is_grouped(c):
        # every TAFE defect: tidy TAFE's text again, or (no TAFE text) write the probable description again
        from ..services.description_estimate import estimate_for_part
        warnings, estimated = [], False
        for part in tafe_parts(c):
            vals = part_vals(c, part)
            if vals.get("part.description"):
                vals["_ai_pending"] = True
                save_part_vals(c, part, vals)
            elif pkey(c, part, "part.description") not in locked(c):
                vals.pop("_estimate_tried", None)
                save_part_vals(c, part, vals)
                part.description = PENDING_DESC
                warnings += estimate_for_part(db, c, part)
                estimated = True
        warnings += ai_process(db, c)
        touch(c, admin)
        return finish(db, c, admin, affects_display=estimated and c.status_code == PUBLISHED,
                      extra={"warnings": warnings})
    from ..services.tafe_complaints import jdump, jload
    vals = jload(c.tafe_values, {})
    if not vals.get("part.description"):
        # TAFE gave no text: write (or re-write) the probable description from the history, with Hindi / Tamil
        from ..services.description_estimate import estimate_for_complaint
        from ..services.tafe_complaints import PENDING_DESC, locked
        if "part.description" in locked(c):
            err(409, "edited", "The description was edited by a person, so it is not replaced.")
        vals.pop("_estimate_tried", None)
        c.tafe_values = jdump(vals)
        c.parts[0].description = PENDING_DESC
        warnings = estimate_for_complaint(db, c)
        touch(c, admin)
        return finish(db, c, admin, affects_display=c.status_code == PUBLISHED, extra={"warnings": warnings})
    vals["_ai_pending"] = True
    c.tafe_values = jdump(vals)
    warnings = ai_process(db, c)
    touch(c, admin)
    return finish(db, c, admin, affects_display=False, extra={"warnings": warnings})
