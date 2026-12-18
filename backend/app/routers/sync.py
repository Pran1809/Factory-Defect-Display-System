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
from ..services.tafe_sync import (
    LARGE_SYNC_DAYS, RangeError, SyncBusy, busy_run, check_range, execute, now_ist, preview, reopen_failed, run_json,
    next_scheduled, scheduled_tick, start_manual, weekday_number, yesterday_ist,
)

WEEKDAY_NAMES = {0: "Monday", 1: "Tuesday", 2: "Wednesday", 3: "Thursday", 4: "Friday", 5: "Saturday", 6: "Sunday"}
from ..services.translator import ai_status
from .common import err

router = APIRouter(tags=["sync"])
log = logging.getLogger("sync")

PC_CHUNK_SECONDS = 120   # on the PC one request works this long; the page asks it to continue
PREVIEW_SECONDS = 600    # a preview has no saved state to continue from, so it may work longer in one request


def _budget() -> float:
    return get_settings().sync_budget_seconds() or PC_CHUNK_SECONDS


@router.get("/api/admin/sync/status")
def sync_status(db: Session = Depends(get_db), admin=Depends(require_admin)):
    s = get_settings()
    runs = db.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(1)).scalars().all()
    return {
        "configured": s.tafe_configured, "tafe_url": s.tafe_url, "plants": s.tafe_plant_list,
        "company": s.tafe_company, "sync_days": s.tafe_sync_days,
        "schedule_scope": "weekly" if weekday_number(s.tafe_sync_weekday) is not None else "yesterday",
        "schedule_day": yesterday_ist().isoformat(),
        "weekday": WEEKDAY_NAMES.get(weekday_number(s.tafe_sync_weekday)),
        "weekly_days": s.tafe_weekly_days,
        "next_run": (lambda t: t.isoformat(timespec="minutes") if t else None)(next_scheduled()),
        "issues_per_complaint": s.tafe_issues_per_complaint, "expiry_days": s.tafe_expiry_days,
        "draft_days": s.tafe_draft_days,
        "group_with_ai": s.tafe_group_with_ai,
        "times": [t.strip() for t in s.tafe_sync_times.split(",") if t.strip()],
        "where": "vercel" if on_vercel() else "pc", "scheduler_on": (s.tafe_scheduler and not on_vercel()),
        "cron_secret_set": bool(s.cron_secret), "auto_ai": s.tafe_auto_ai, "ai": ai_status(),
        "busy": bool(busy_run(db)), "last_run": run_json(runs[0]) if runs else None,
    }


class SyncIn(BaseModel):
    days: int | None = Field(None, ge=1, le=1200)
    date_from: date | None = None
    date_to: date | None = None
    confirmed: bool = False       # set only by the confirmation dialog of the Sync page (or a deliberate script)
    confirm_large: bool = False   # also needed when the range is longer than LARGE_SYNC_DAYS

    @model_validator(mode="after")
    def check(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("The start date is after the end date.")
        return self


def _plan(body: SyncIn) -> tuple[date, date, dict]:
    """The dates a Sync now with these settings would read (nothing is started). Impossible or mistyped dates are
    refused (422); a long range or an old start date needs the extra confirmation ("large")."""
    s = get_settings()
    to = body.date_to or now_ist().date()
    frm = body.date_from or to - timedelta(days=(body.days or s.tafe_sync_days) - 1)
    try:
        r = check_range(frm, to)
    except RangeError as e:
        err(422, "invalid_dates", str(e), fields={"date_from": str(e)})
    return frm, to, {"date_from": frm.isoformat(), "date_to": to.isoformat(), "days": r["days"],
                     "plants": s.tafe_plant_list, "large": r["large"], "large_days": LARGE_SYNC_DAYS,
                     "old": r["old"], "reasons": r["reasons"]}


def _need_tafe() -> None:
    if not get_settings().tafe_configured:
        err(409, "tafe_not_configured", "TAFE Channel is not set up. Add TAFE_USER and TAFE_PASS to the server "
            "settings (backend/.env on the PC, Environment Variables on Vercel).")


def _confirmations(body: SyncIn, plan: dict) -> None:
    if not body.confirmed:
        err(428, "confirm_required", "Confirm the dates first.", plan=plan)
    if plan["large"] and not body.confirm_large:
        err(428, "confirm_large_required", "Confirm this range first: " + "; ".join(plan["reasons"]) + ".", plan=plan)


@router.post("/api/admin/sync/plan")
def sync_plan(body: SyncIn, admin=Depends(require_admin)):
    """For the Sync page's confirmation dialog: the dates and plants a sync would read. Never starts anything."""
    return _plan(body)[2]


@router.post("/api/admin/sync/preview")
def sync_preview(body: SyncIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Dry run: reads TAFE like a sync and answers what the sync WOULD create / update / leave unchanged / skip.
    Nothing is saved: no notification, complaint, sync run or log (see tafe_sync.preview)."""
    _need_tafe()
    frm, to, plan = _plan(body)
    _confirmations(body, plan)
    if busy_run(db):
        err(409, "sync_busy", "A TAFE sync is running. Preview after it has finished.")
    db.rollback()
    log.info("Sync preview by admin %s: %s to %s (%d days)", admin.id, frm, to, plan["days"])
    result = preview(db, frm, to, budget=get_settings().sync_budget_seconds() or PREVIEW_SECONDS)
    if result["login_failed"]:
        err(502, "tafe_login_failed", result["error"] or "TAFE Channel sign-in failed.")
    return result


@router.post("/api/admin/sync/start")
def sync_start(body: SyncIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    _need_tafe()
    frm, to, plan = _plan(body)
    n_days = plan["days"]
    # A sync reads TAFE for minutes, so it never starts from a stray or repeated request: the Sync page sends
    # confirmed=true only after the person pressed Start in its confirmation dialog.
    _confirmations(body, plan)
    log.info("Sync now confirmed by admin %s: %s to %s (%d days)", admin.id, frm, to, n_days)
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
    _need_tafe()   # before anything is changed: a clear answer, not a run marked failed
    other = busy_run(db, exclude=run.id)
    if other:
        err(409, "sync_busy", "Another TAFE sync is running. Continue this one after it has finished.")
    if run.status in ("failed", "incomplete"):   # only the searches that failed are read again
        # (an interrupted run - still "running" but silent for STALE_MINUTES - simply continues where it stopped)
        reopen_failed(run)
        db.commit()
    try:
        run = execute(db, run.id, _budget())
    except SyncBusy as e:
        err(409, "sync_busy", str(e))
    return run_json(run)


@router.post("/api/admin/sync/runs/{run_id}/restore-deleted")
def sync_restore_deleted(run_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """The run skipped notifications because their complaints had been deleted on purpose: allow the sync to make
    complaints for them again (the next sync of those dates does). Nothing else is changed; nothing is created here."""
    from ..models import TafeNotification
    from ..services.tafe_complaints import jdump, jload
    from ..services.tafe_sync import _log
    run = db.get(SyncRun, run_id)
    if not run:
        err(404, "not_found", "Sync run not found.")
    if busy_run(db):
        err(409, "sync_busy", "A TAFE sync is running. Try again when it has finished.")
    prog = jload(run.progress, {})
    # skipped as 'deleted on purpose', and those whose complaints this run deleted (never published in time)
    nos = sorted({no for no, o in prog.get("outcomes", {}).items() if o == "deleted"} | set(prog.get("auto_deleted_nos", [])))
    restored, dates = [], []
    for i in range(0, len(nos), 500):
        for n in db.execute(select(TafeNotification).where(TafeNotification.notification_no.in_(nos[i:i + 500]))).scalars():
            d = jload(n.detail, {})
            if d.pop("_dismissed", None):
                n.detail = jdump(d) if d else None
                restored.append(n.notification_no)
                if n.notification_date:
                    dates.append(n.notification_date)
    if restored:
        _log(run, f"{len(restored)} notification(s) whose complaint had been deleted may become complaints again "
                  f"(allowed by {admin.username}); the next sync of these dates makes them")
    db.commit()
    # the dates a Sync now must cover to make their complaints again
    frm = min(dates + [run.date_from]) if restored else run.date_from
    to = max(dates + [run.date_to]) if restored else run.date_to
    return {"restored": len(restored), "notification_nos": sorted(restored),
            "date_from": frm.isoformat(), "date_to": to.isoformat()}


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
