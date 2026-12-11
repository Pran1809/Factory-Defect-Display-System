"""Photos and videos of a defective part, each in its CORRECT or INCORRECT category."""
import logging
import time
import uuid
from typing import Literal

import jwt
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import IMAGE, PUBLISHED, MediaAttachment
from ..schemas import DirectUploadDoneIn, DirectUploadIn, MediaLabelIn
from ..security import require_admin
from ..services import storage
from ..services.media_store import SUPABASE, StorageError, get_store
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
            name, backend = storage.commit(c.id, r)
            stored.append((name, backend))
            c.media.append(MediaAttachment(
                complaint_id=c.id, part_id=part_id, media_type=r.media_type, stored_filename=name,
                original_filename=r.original_filename, mime_type=r.mime_type, size_bytes=r.size,
                width=r.width, height=r.height, sha256=r.sha256, sort_order=order, uploaded_by_id=admin.id,
                label=label, storage_backend=backend))
        photos = sum(r.media_type == "image" for r in received)
        touch(c, admin)
        record_event(db, c, "media_added", admin.id,
                     note=f"{part_label(c, owner)} {CATEGORY[label]}: {photos} photo(s), {len(received) - photos} video(s)")
        db.flush()
        return finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    except BaseException:
        db.rollback()
        storage.delete_stored(stored)
        for r in received:
            storage.discard(r)  # files already moved are gone from tmp; this only removes leftovers
        raise


# ---------------------------------------------------------------------------------------------------------------
# Direct uploads: the browser sends the file straight to the private Supabase bucket with a one-time signed link.
# Needed on Vercel, whose functions refuse request bodies over ~4.5 MB. The server still decides the object path,
# checks the limits before issuing the link, and checks the stored file's real content before any row is created.
# ---------------------------------------------------------------------------------------------------------------
DIRECT_TYPES = {"image/jpeg": ("image", ".jpg"), "image/png": ("image", ".png"), "image/webp": ("image", ".webp"),
                "video/mp4": ("video", ".mp4"), "video/webm": ("video", ".webm")}
TICKET_SECONDS = 2 * 60 * 60  # the same life as Supabase's signed upload links


def direct_uploads_on() -> bool:
    s = get_settings()
    return s.storage_mode == SUPABASE and s.supabase_direct_uploads


def _check_room(c, part_id: int, label: str, kind: str, adding: int = 1):
    s = get_settings()
    limit, plural = (s.max_videos_per_part, "videos") if kind == "video" else (s.max_images_per_part, "photos")
    have = sum(m.media_type == kind and m.label == label for m in c.media_for(part_id))
    if have + adding > limit:
        err(400, "too_many_files", f"The {CATEGORY[label]} media of this part can have at most {limit} {plural} "
            f"({have} already added).")


def _ticket(data: dict) -> str:
    return jwt.encode({**data, "typ": "media_upload", "exp": int(time.time()) + TICKET_SECONDS},
                      get_settings().resolved_secret_key(), algorithm="HS256")


def _read_ticket(ticket: str) -> dict:
    try:
        data = jwt.decode(ticket, get_settings().resolved_secret_key(), algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        err(400, "upload_expired", "The upload link has expired. Add the file again.")
    except jwt.PyJWTError:
        err(400, "bad_ticket", "This upload could not be confirmed. Add the file again.")
    if data.get("typ") != "media_upload":
        err(400, "bad_ticket", "This upload could not be confirmed. Add the file again.")
    return data


@router.post("/complaints/{complaint_id}/media/upload-url")
def direct_upload_url(complaint_id: int, body: DirectUploadIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Step 1: a one-time link to upload ONE photo or video of one part, in one category, straight to storage."""
    if not direct_uploads_on():
        err(409, "direct_upload_off", "Direct uploads are not used on this server. Send the file to /media instead.")
    kind_ext = DIRECT_TYPES.get(body.content_type.lower())
    if not kind_ext:
        err(400, "invalid_media", f"'{storage.safe_display_name(body.filename)}' is not a supported file. Use {storage.ACCEPTED}.")
    kind, ext = kind_ext
    name = storage.safe_display_name(body.filename)
    if body.size > storage.limit_bytes(kind):
        storage.too_large(name, kind)
    c = load(db, complaint_id)
    if not any(p.id == body.part_id for p in c.parts):
        err(404, "not_found", "That defective part does not belong to this complaint.")
    _check_room(c, body.part_id, body.label, kind)
    key = storage.new_key(c.id, ext)
    try:
        link = get_store(SUPABASE).upload_url(key)
    except StorageError as e:
        storage.storage_failed(e)
    ticket = _ticket({"k": key, "c": c.id, "p": body.part_id, "l": body.label, "t": kind, "n": name,
                      "a": admin.id, "j": uuid.uuid4().hex})
    return {"upload_url": link["url"], "method": "PUT", "ticket": ticket, "path": key, "expires_in": TICKET_SECONDS}


@router.post("/complaints/{complaint_id}/media/complete", status_code=201)
def direct_upload_complete(complaint_id: int, body: DirectUploadDoneIn, db: Session = Depends(get_db),
                           admin=Depends(require_admin)):
    """Step 2: after the browser uploaded the file, check what actually arrived in storage and record it.
    An invalid file is removed from the bucket again; nothing is recorded for it."""
    t = _read_ticket(body.ticket)
    if t.get("c") != complaint_id or t.get("a") != admin.id:
        err(400, "bad_ticket", "This upload belongs to another complaint or user.")
    key, part_id, label, kind, name = t["k"], t["p"], t["l"], t["t"], t["n"]
    if not key.startswith(f"complaint_{complaint_id}/"):
        err(400, "bad_ticket", "This upload could not be confirmed. Add the file again.")
    c = load(db, complaint_id)
    if any(m.stored_filename == key for m in c.media):  # sent twice (for example a retry): already recorded
        return finish(db, c, admin, affects_display=False)
    store = get_store(SUPABASE)
    tmp = storage.incoming_dir() / f"{uuid.uuid4().hex}.part"
    keep = False
    try:
        try:
            got = store.fetch_to(key, tmp, storage.limit_bytes(kind))
        except FileNotFoundError:
            err(400, "upload_missing", f"'{name}' did not arrive in storage. Add the file again.")
        except StorageError as e:
            storage.storage_failed(e)
        if got > storage.limit_bytes(kind):
            storage.too_large(name, kind)
        r = storage.inspect_file(tmp, name)
        if r.media_type != kind:
            err(400, "invalid_media", f"'{name}' is not the kind of file it claimed to be.")
        c = load(db, complaint_id, lock=True)
        owner = next((p for p in c.parts if p.id == part_id), None)
        if owner is None:
            err(404, "not_found", "That defective part no longer exists.")
        _check_room(c, part_id, label, kind)
        order = max((m.sort_order for m in c.media_for(part_id)), default=-1) + 1
        c.media.append(MediaAttachment(
            complaint_id=c.id, part_id=part_id, media_type=r.media_type, stored_filename=key,
            original_filename=name, mime_type=r.mime_type, size_bytes=r.size, width=r.width, height=r.height,
            sha256=r.sha256, sort_order=order, uploaded_by_id=admin.id, label=label, storage_backend=SUPABASE))
        touch(c, admin)
        record_event(db, c, "media_added", admin.id, note=f"{part_label(c, owner)} {CATEGORY[label]}: "
                     f"{'1 photo' if kind == 'image' else '1 video'}")
        db.flush()
        out = finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
        keep = True
        return out
    except HTTPException as e:
        db.rollback()
        if e.status_code == 502:
            keep = True  # storage was unreachable: the uploaded object may be fine, so a retry can still confirm it
        else:
            log.info("direct upload rejected (%s): %s", e.detail.get("code") if isinstance(e.detail, dict) else e.status_code, key)
        raise
    finally:
        tmp.unlink(missing_ok=True)
        if not keep:
            store.remove([key])  # never leave an unrecorded or invalid object in the bucket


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
    name, kind = (m.stored_filename, m.storage_backend), "photo" if m.media_type == "image" else "video"
    where = part_label(c, owner) if owner else "general media"
    c.media.remove(m)
    db.delete(m)
    touch(c, admin)
    record_event(db, c, "media_removed", admin.id, note=f"{where}: {kind} removed")
    db.flush()
    out = finish(db, c, admin, affects_display=c.status_code == PUBLISHED)
    storage.delete_stored([name])  # only after the database change succeeded
    return out
