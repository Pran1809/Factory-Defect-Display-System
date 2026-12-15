"""TAFE sync: status, manual runs (Sync now / Re-sync), run history, and the scheduled trigger for Vercel Cron."""
import hmac
import logging
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings, on_vercel
from ..db import get_db
from ..models import SyncRun
from ..security import require_admin
from ..services.tafe_sync import SyncBusy, busy_run, execute, run_json, scheduled_tick, start_manual
from ..services.translator import ai_status
from .common import err

router = APIRouter(tags=["sync"])
log = logging.getLogger("sync")

PC_CHUNK_SECONDS = 120   # on the PC one request works this long; the page asks it to continue


def _budget() -> float:
    return get_settings().sync_budget_seconds() or PC_CHUNK_SECONDS


@router.get("/api/admin/sync/status")
def sync_status(db: Session = Depends(get_db), admin=Depends(require_admin)):
    s = get_settings()
    runs = db.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(1)).scalars().all()
    return {
        "configured": s.tafe_configured, "tafe_url": s.tafe_url, "plants": s.tafe_plant_list,
        "company": s.tafe_company, "sync_days": s.tafe_sync_days, "complaint_days": s.tafe_complaint_days,
        "times": [t.strip() for t in s.tafe_sync_times.split(",") if t.strip()],
        "where": "vercel" if on_vercel() else "pc", "scheduler_on": (s.tafe_scheduler and not on_vercel()),
        "cron_secret_set": bool(s.cron_secret), "auto_ai": s.tafe_auto_ai, "ai": ai_status(),
        "busy": bool(busy_run(db)), "last_run": run_json(runs[0]) if runs else None,
    }


class SyncIn(BaseModel):
    days: int | None = Field(None, ge=1, le=1200)
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def check(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("The start date is after the end date.")
        return self


@router.post("/api/admin/sync/start")
def sync_start(body: SyncIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    s = get_settings()
    if not s.tafe_configured:
        err(409, "tafe_not_configured", "TAFE Channel is not set up. Add TAFE_USER and TAFE_PASS to the server "
            "settings (backend/.env on the PC, Environment Variables on Vercel).")
    to = body.date_to or date.today()
    frm = body.date_from or to - timedelta(days=(body.days or s.tafe_sync_days) - 1)
    try:
        run = start_manual(db, frm, to, admin.id)
    except SyncBusy as e:
        err(409, "sync_busy", str(e))
    run = execute(db, run.id, _budget())
    return run_json(run)


@router.post("/api/admin/sync/runs/{run_id}/continue")
def sync_continue(run_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    run = db.get(SyncRun, run_id)
    if not run:
        err(404, "not_found", "Sync run not found.")
    if run.status == "done":
        return run_json(run)
    if run.status == "failed":
        from ..services.tafe_complaints import jdump, jload
        prog = jload(run.progress, {})
        failed = prog.get("failed", {})
        prog["done"] = [i for i in prog.get("done", []) if str(i) not in failed]   # failed searches run again
        prog["failed"] = {}
        run.progress, run.status, run.error = jdump(prog), "partial", None
        run.tries += 1
        db.commit()
    try:
        run = execute(db, run.id, _budget())
    except SyncBusy as e:
        err(409, "sync_busy", str(e))
    return run_json(run)


@router.get("/api/admin/sync/runs")
def sync_runs(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), admin=Depends(require_admin)):
    runs = db.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(limit)).scalars().all()
    out = []
    for r in runs:
        j = run_json(r)
        j["log"] = j["log"][-8:]
        out.append(j)
    return out


@router.get("/api/admin/sync/runs/{run_id}")
def sync_run(run_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    run = db.get(SyncRun, run_id)
    if not run:
        err(404, "not_found", "Sync run not found.")
    return run_json(run)


@router.get("/api/cron/tafe-sync")
def cron_tafe_sync(request: Request, db: Session = Depends(get_db)):
    """Vercel Cron calls this (GET, 'Authorization: Bearer <CRON_SECRET>'). It starts, continues or retries the
    current slot's sync. Without CRON_SECRET set it refuses, so nobody else can start syncs."""
    s = get_settings()
    secret = (s.cron_secret or "").strip()
    if not secret:
        err(503, "cron_not_configured", "CRON_SECRET is not set on the server.")
    sent = request.headers.get("authorization", "")
    if not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
        err(401, "unauthorized", "Not allowed.")
    if not s.tafe_configured:
        return {"ok": False, "message": "TAFE_USER / TAFE_PASS not set"}
    run = scheduled_tick(db, budget=_budget())
    return {"ok": True, "run": None if run is None else {"key": run.run_key, "status": run.status}}
