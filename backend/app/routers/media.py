"""Photos and videos of a defective part, or general media of the whole complaint."""
import logging
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import IMAGE, PUBLISHED, MediaAttachment
from ..schemas import MediaLabelIn
from ..security import require_admin
from ..services import storage
from ..services.lifecycle import part_label, record_event
from .common import err, finish, load, touch

router = APIRouter(prefix="/api/admin", tags=["media"])
log = logging.getLogger("media")


@router.post("/complaints/{complaint_id}/media", status_code=201)
async def upload_media(complaint_id: int, files: list[UploadFile] = File(...), part_id: int | None = Form(None),
                       label: Literal["correct", "defective"] | None = Form(None),
                       db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Add photos / videos to one defective part (part_id) or, without part_id, to the complaint in general.
    label marks the photos of this request as correct or defective; videos are never marked.

    All files are checked before any is stored: if one is invalid nothing from this request is kept."""
    if not files:
        err(400, "no_files", "Choose at least one photo or video.")
    c = load(db, complaint_id)
    owner = None
    if part_id is not None:
        owner = next((p for p in c.parts if p.id == part_id), None)
        if owner is None:
            err(404, "not_found", "That defective part does not belong to this complaint.")
    received, stored = [], []
    try:
        for f in files:
            received.append(await storage.receive(f))
        c = load(db, complaint_id, lock=True)
        s = get_settings()
        existing = c.media_for(part_id)
        for kind, limit, plural in (("image", s.max_images_per_part, "photos"), ("video", s.max_videos_per_part, "videos")):
            have = sum(m.media_type == kind for m in existing)
            new = sum(r.media_type == kind for r in received)
            if new and have + new > limit:
                where = "this part" if part_id is not None else "the general media"
                err(400, "too_many_files", f"{where.capitalize()} can have at most {limit} {plural} "
                    f"({have} already added).")
        order = max((m.sort_order for m in existing), default=-1)
        for r in received:
            order += 1
            name = storage.commit(c.id, r)
            stored.append(name)
            c.media.append(MediaAttachment(
                complaint_id=c.id, part_id=part_id, media_type=r.media_type, stored_filename=name,
                original_filename=r.original_filename, mime_type=r.mime_type, size_bytes=r.size,
                width=r.width, height=r.height, sha256=r.sha256, sort_order=order, uploaded_by_id=admin.id,
                label=label if r.media_type == IMAGE else None))
        photos = sum(r.media_type == "image" for r in received)
        where = part_label(c, owner) if owner else "general media"
        touch(c, admin)
        record_event(db, c, "media_added", admin.id,
                     note=f"{where}: {photos} photo(s), {len(received) - photos} video(s)")
        db.flush()
        return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    except BaseException:
        db.rollback()
        storage.delete_files(stored)
        for r in received:
            storage.discard(r)  # files already moved are gone from tmp; this only removes leftovers
        raise


@router.put("/media/{media_id}")
def mark_media(media_id: int, body: MediaLabelIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Marks ONE photo as correct or defective, or removes its mark. The file itself is not changed."""
    m = db.get(MediaAttachment, media_id)
    if not m:
        err(404, "not_found", "File not found.")
    c = load(db, m.complaint_id, lock=True)
    m = next((x for x in c.media if x.id == media_id), None)
    if m is None:
        err(404, "not_found", "File not found.")
    if m.media_type != IMAGE:
        err(400, "not_a_photo", "Only photos can be marked as correct or defective.")
    if m.label == body.label:
        return finish(db, c, admin, affects_display=False)
    m.label = body.label
    owner = next((p for p in c.parts if p.id == m.part_id), None)
    where = part_label(c, owner) if owner else "general media"
    touch(c, admin)
    record_event(db, c, "media_marked", admin.id, note=f"{where}: photo marked {body.label or 'with no mark'}")
    return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)


@router.delete("/media/{media_id}")
def delete_media(media_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Removes ONE file. Other media of the same part or complaint is untouched."""
    m = db.get(MediaAttachment, media_id)
    if not m:
        err(404, "not_found", "File not found.")
    c = load(db, m.complaint_id, lock=True)
    m = next((x for x in c.media if x.id == media_id), None)
    if m is None:
        err(404, "not_found", "File not found.")
    owner = next((p for p in c.parts if p.id == m.part_id), None)
    name, kind = m.stored_filename, "photo" if m.media_type == "image" else "video"
    where = part_label(c, owner) if owner else "general media"
    c.media.remove(m)
    db.delete(m)
    touch(c, admin)
    record_event(db, c, "media_removed", admin.id, note=f"{where}: {kind} removed")
    db.flush()
    out = finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    storage.delete_files([name])  # only after the database change succeeded
    return out
