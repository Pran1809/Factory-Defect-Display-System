"""Public (no login) endpoints for the Smart TV display."""
import asyncio
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..config import get_settings
from ..models import PUBLISHED, Complaint, ComplaintPhoto, DefectivePart, MediaAttachment
from ..security import admin_from_request
from ..serializers import display_json
from ..services import storage
from ..services.lifecycle import display_blockers
from ..services.realtime import hub

router = APIRouter(tags=["public"])


@router.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(1))
    return {"status": "ok"}


@router.get("/api/public/display")
def display_feed(db: Session = Depends(get_db)):
    rows = db.execute(
        select(Complaint).where(Complaint.status_code == PUBLISHED)
        .options(selectinload(Complaint.parts).selectinload(DefectivePart.translations),
                 selectinload(Complaint.parts).selectinload(DefectivePart.hindi_translations),
                 selectinload(Complaint.media))
        .order_by(Complaint.published_at.desc(), Complaint.id.desc())
    ).scalars().all()
    items = [display_json(c) for c in rows if not display_blockers(c)]  # defence in depth
    version = hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return {"version": version, "complaints": items,
            "settings": {"video_max_hold_seconds": get_settings().tv_video_max_hold_seconds}}


@router.get("/api/photos/{photo_id}/file")
def photo_file(photo_id: int, request: Request, db: Session = Depends(get_db)):
    p = db.execute(select(ComplaintPhoto).where(ComplaintPhoto.id == photo_id)
                   .options(selectinload(ComplaintPhoto.complaint))).scalar_one_or_none()
    if not p:
        raise HTTPException(404)
    is_public = p.complaint.status_code == PUBLISHED
    if not is_public and not admin_from_request(request, db):
        raise HTTPException(404)  # unpublished photos are not visible publicly
    path = storage.file_path(p.stored_filename)
    if not path.exists():
        raise HTTPException(404)
    cache = "public, max-age=86400" if is_public else "private, max-age=300"
    return FileResponse(path, media_type=p.mime_type, headers={"Cache-Control": cache})


@router.get("/api/media/{media_id}/file")
def media_file(media_id: int, request: Request, db: Session = Depends(get_db)):
    """Public only while the complaint is published; otherwise administrators only. Supports Range requests
    so videos can start playing and be skipped through."""
    m = db.execute(select(MediaAttachment).where(MediaAttachment.id == media_id)
                   .options(selectinload(MediaAttachment.complaint))).scalar_one_or_none()
    if not m:
        raise HTTPException(404)
    is_public = m.complaint.status_code == PUBLISHED
    if not is_public and not admin_from_request(request, db):
        raise HTTPException(404)
    path = storage.file_path(m.stored_filename)
    if not path.exists():
        raise HTTPException(404)
    cache = "public, max-age=86400" if is_public else "private, max-age=300"
    return FileResponse(path, media_type=m.mime_type,
                        headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff",
                                 "Content-Disposition": "inline"})


@router.websocket("/ws/display")
async def display_socket(ws: WebSocket):
    await hub.connect(ws)
    try:
        await ws.send_text(json.dumps({"type": "hello"}))
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=25)
                if msg == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
            except asyncio.TimeoutError:
                await ws.send_text(json.dumps({"type": "ping"}))  # keeps proxies from closing the socket
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.disconnect(ws)
