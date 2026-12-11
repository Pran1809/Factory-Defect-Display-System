"""Photos and videos of a defective part, each in its CORRECT or INCORRECT category."""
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


CATEGORY = {"correct": "CORRECT", "defective": "INCORRECT"}


@router.post("/complaints/{complaint_id}/media", status_code=201)
async def upload_media(complaint_id: int, files: list[UploadFile] = File(...), part_id: int | None = Form(None),
                       label: Literal["correct", "defective"] | None = Form(None),
                       db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Add photos / videos to ONE defective part, in ONE category: label 'correct' (CORRECT) or 'defective' (INCORRECT).

    Every new file belongs to its complaint, its part and its category. Complaint-level (general) media and
    unclassified media from earlier versions are still shown and can be removed, but no new ones are accepted.
    Each part has its own limits per category. All files are checked before any is stored: if one is invalid
    nothing from this request is kept."""
    if not files:
        err(400, "no_files", "Choose at least one photo or video.")
    if part_id is None:
        err(400, "part_required", "Choose the defective part these photos and videos belong to.")
    if label is None:
        err(400, "category_required", "Choose CORRECT or INCORRECT for these photos and videos.")
    c = load(db, complaint_id)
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
        same = [m for m in existing if m.label == label]
        for kind, limit, plural in (("image", s.max_images_per_part, "photos"), ("video", s.max_videos_per_part, "videos")):
            have = sum(m.media_type == kind for m in same)
            new = sum(r.media_type == kind for r in received)
            if new and have + new > limit:
                err(400, "too_many_files", f"The {CATEGORY[label]} media of this part can have at most {limit} {plural} "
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
                label=label))
        photos = sum(r.media_type == "image" for r in received)
        touch(c, admin)
        record_event(db, c, "media_added", admin.id,
                     note=f"{part_label(c, owner)} {CATEGORY[label]}: {photos} photo(s), {len(received) - photos} video(s)")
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
    """Moves ONE photo or video to CORRECT ('correct') or INCORRECT ('defective') within its own part, or removes its
    classification (null). It never moves the file to another part. The file itself is not changed."""
    m = db.get(MediaAttachment, media_id)
    if not m:
        err(404, "not_found", "File not found.")
    c = load(db, m.complaint_id, lock=True)
    m = next((x for x in c.media if x.id == media_id), None)
    if m is None:
        err(404, "not_found", "File not found.")
    if m.label == body.label:
        return finish(db, c, admin, affects_display=False)
    m.label = body.label
    owner = next((p for p in c.parts if p.id == m.part_id), None)
    where = part_label(c, owner) if owner else "general media"
    kind = "photo" if m.media_type == IMAGE else "video"
    touch(c, admin)
    record_event(db, c, "media_marked", admin.id,
                 note=f"{where}: {kind} marked {CATEGORY.get(body.label, 'unclassified')}")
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
