"""Public (no login) endpoints for the Smart TV display."""
import asyncio
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db, utcnow
from ..config import get_settings, on_vercel
from ..models import PUBLISHED, Complaint, ComplaintPhoto, DefectivePart, MediaAttachment
from ..security import admin_from_request
from ..serializers import display_json
from ..services import storage
from ..services.lifecycle import display_blockers
from ..services.realtime import hub

router = APIRouter(tags=["public"])


@router.get("/api/health")
def health():
    """200 {"status": "ok"} when the database answers and startup had no problems. Otherwise 503 with short,
    secret-free reasons (no addresses, passwords or keys), so a broken deployment says what to fix."""
    from ..main import STARTUP_PROBLEMS  # filled in by the startup steps (on Vercel)
    from ..services.db_copy import safe_error
    problems = list(STARTUP_PROBLEMS)
    try:  # the session is opened here, so even an engine / SSL set-up error is reported instead of a bare 500
        gen = get_db()
        db = next(gen)
        try:
            db.execute(select(1))
        finally:
            gen.close()
    except Exception as e:  # noqa: BLE001
        problems.append(f"database: {safe_error(e)}")
    if problems:
        return JSONResponse({"status": "error", "problems": problems}, status_code=503)
    return {"status": "ok"}


@router.get("/api/public/display")
def display_feed(request: Request, db: Session = Depends(get_db)):
    rows = db.execute(
        select(Complaint).where(Complaint.status_code == PUBLISHED)
        .options(selectinload(Complaint.parts).selectinload(DefectivePart.translations),
                 selectinload(Complaint.parts).selectinload(DefectivePart.hindi_translations),
                 selectinload(Complaint.media), selectinload(Complaint.tafe_notifications))
        .order_by(Complaint.published_at.desc(), Complaint.id.desc())
    ).scalars().all()
    from ..services.tafe_groups import is_expired
    now = utcnow()
    # defence in depth; an expired TAFE complaint leaves the TV at once (the next sync also archives it)
    shown = [c for c in rows if not display_blockers(c) and not is_expired(c, now)]
    from ..services.repeat import RepeatIndex
    repeats = RepeatIndex.for_complaints(db, shown)   # two queries for the whole feed, not two per part
    items = [display_json(c, repeats) for c in shown]
    s = get_settings()
    settings = {"video_max_hold_seconds": s.tv_video_max_hold_seconds,
                # Vercel functions cannot keep a WebSocket open: the TV must not keep trying there.
                "live_updates": not on_vercel(),
                "poll_seconds": s.tv_poll_seconds, "reload_hours": s.tv_reload_hours}
    # The settings are part of the version, so a TV also picks up a changed setting (not only new complaints).
    payload = json.dumps({"complaints": items, "settings": settings}, sort_keys=True, ensure_ascii=False)
    version = hashlib.sha256(payload.encode()).hexdigest()[:16]
    # Each TV asks every minute. When nothing changed, answer "304 Not Modified" with no body: the browser keeps
    # using the copy it already has (no-cache = always ask, never use it without asking).
    tag = f'"{version}"'
    headers = {"ETag": tag, "Cache-Control": "no-cache"}
    if tag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    return JSONResponse({"version": version, "complaints": items, "settings": settings}, headers=headers)


@router.get("/api/photos/{photo_id}/file")
def photo_file(photo_id: int, request: Request, db: Session = Depends(get_db)):
    p = db.execute(select(ComplaintPhoto).where(ComplaintPhoto.id == photo_id)
                   .options(selectinload(ComplaintPhoto.complaint))).scalar_one_or_none()
    if not p:
        raise HTTPException(404)
    is_public = p.complaint.status_code == PUBLISHED
    if not is_public and not admin_from_request(request, db):
        raise HTTPException(404)  # unpublished photos are not visible publicly
    return storage.serve(p.stored_filename, p.storage_backend, p.mime_type, is_public, fresh="retry" in request.query_params)


@router.get("/api/media/{media_id}/file")
def media_file(media_id: int, request: Request, db: Session = Depends(get_db)):
    """Public only while the complaint is published; otherwise administrators only. A local file is sent with
    Range support (videos can be skipped through); a Supabase file is a redirect to a short-lived signed link,
    which supports Range requests too."""
    m = db.execute(select(MediaAttachment).where(MediaAttachment.id == media_id)
                   .options(selectinload(MediaAttachment.complaint))).scalar_one_or_none()
    if not m:
        raise HTTPException(404)
    is_public = m.complaint.status_code == PUBLISHED
    if not is_public and not admin_from_request(request, db):
        raise HTTPException(404)
    return storage.serve(m.stored_filename, m.storage_backend, m.mime_type, is_public, fresh="retry" in request.query_params)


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
