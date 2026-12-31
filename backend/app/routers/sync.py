"""TAFE sync: status, manual runs (Sync now / Re-sync), run history, and the scheduled trigger for Vercel Cron."""
import hmac
import logging
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, SecretStr, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings, on_vercel
from ..db import get_db
from ..models import Administrator, SyncRun
from ..security import LoginThrottle, require_admin, verify_password
from ..services import tafe_login
from ..services.tafe.client import OutOfTime, TafeRejected
from ..services.tafe.jsf import TafeError
from ..services.tafe_sync import (
    LARGE_SYNC_DAYS, RangeError, SyncBusy, _lock_starts, busy_run, check_range, execute, forget_sessions, now_ist, preview, reopen_failed, run_json,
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
        "configured": tafe_login.configured(db), "login": tafe_login.describe(db), "tafe_url": s.tafe_url, "plants": s.tafe_plant_list,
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


def _need_tafe(db: Session) -> None:
    try:
        login = tafe_login.current(db)
    except tafe_login.LoginUnreadable as e:
        err(409, "tafe_login_unreadable", str(e))
    if login is None:
        err(409, "tafe_not_configured", "TAFE Channel is not set up. Enter the TAFE login on the TAFE sync page.")


# ---------------------------------------------------------------- the TAFE login: can be changed, never read

admin_password_throttle = LoginThrottle(max_failures=5)


class TafeLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=100, repr=False)
    password: SecretStr = Field(min_length=1, max_length=200)
    admin_password: SecretStr = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def check(self):
        if not self.username.strip() or not self.password.get_secret_value().strip():
            raise ValueError("Enter the TAFE user name and password.")
        return self


@router.put("/api/admin/tafe-login")
def change_tafe_login(body: TafeLoginIn, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """Replace the TAFE login. Needs the administrator's own password, and is saved (encrypted) only after TAFE
    accepted it. The answer never contains the login; there is no address that returns it."""
    admin_id = admin.id
    key = f"admin-{admin_id}"
    if admin_password_throttle.blocked(key):
        err(429, "too_many_attempts", "Too many wrong passwords. Try again in 15 minutes.")
    if not verify_password(body.admin_password.get_secret_value(), db.get(Administrator, admin_id).password_hash):
        admin_password_throttle.fail(key)
        err(400, "wrong_password", "Your own admin password is incorrect. Nothing was changed.")
    admin_password_throttle.reset(key)
    get_settings().resolved_tafe_cred_key()   # missing on Vercel: a clear 503 before TAFE is contacted
    busy = "A TAFE sync is running. Change the login after it has finished."
    if busy_run(db):
        err(409, "sync_busy", busy)
    if tafe_login.too_many_tries(db):
        err(429, "too_many_attempts", "TAFE refused 3 logins in the last 30 minutes. Wait 30 minutes, so that the TAFE "
            "account is not locked, and check the login on the TAFE website first.")
    db.rollback()   # no database transaction stays open while TAFE answers
    login = tafe_login.Login(body.username.strip(), body.password.get_secret_value())
    try:
        tafe_login.check_with_tafe(login)
    except TafeRejected:
        left = tafe_login.note_failed_try(db)
        log.warning("admin %s: TAFE refused a new TAFE login (nothing saved)", admin_id)
        err(400, "tafe_login_rejected", "TAFE did not accept this user name and password. Nothing was changed. "
            + (f"{left} more {'try' if left == 1 else 'tries'} before a 30 minute wait." if left
               else "Wait 30 minutes before the next try."))
    except (TafeError, OutOfTime) as e:
        log.warning("admin %s: a new TAFE login could not be checked (%s)", admin_id, type(e).__name__)
        err(502, "tafe_unreachable", "TAFE gave no clear answer, so the new login could not be checked. Nothing was "
            "changed. Try again in a few minutes.")
    _lock_starts(db)   # no sync can start between this check and the save
    if busy_run(db):
        db.rollback()
        err(409, "sync_busy", busy)
    tafe_login.save(db, login, admin_id)
    db.commit()
    forget_sessions()
    log.info("admin %s changed the TAFE login", admin_id)
    return tafe_login.describe(db)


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
    _need_tafe(db)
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
    _need_tafe(db)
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
    _need_tafe(db)   # before anything is changed: a clear answer, not a run marked failed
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


@router.get("/api/admin/sync/complaints")
def sync_complaints(state: str | None = Query(None), limit: int = Query(200, ge=1, le=1000),
                    db: Session = Depends(get_db), admin=Depends(require_admin)):
    """READ-ONLY: the complaints made from TAFE, each with its state - pending (draft / off the TV), published,
    expired (its time on the TV was over) or archived (nobody published it in time, or archived by a person) - and,
    for archived and expired ones, why and when. Restoring uses POST /api/admin/complaints/{id}/restore."""
    from sqlalchemy.orm import selectinload
    from ..db import utcnow
    from ..models import TAFE, Complaint
    from ..services.tafe_groups import STATES, archive_after, archive_event, expiry_of, state_of
    if state is not None and state not in STATES:
        err(422, "invalid_state", f"state must be one of: {', '.join(STATES)}.")
    rows = db.execute(select(Complaint).where(Complaint.source == TAFE).order_by(Complaint.id.desc())
                      .options(selectinload(Complaint.events), selectinload(Complaint.parts),
                               selectinload(Complaint.media), selectinload(Complaint.photos),
                               selectinload(Complaint.tafe_notifications))).scalars().all()
    now = utcnow()
    iso = lambda d: d.isoformat() + ("Z" if hasattr(d, "hour") else "") if d else None   # noqa: E731
    counts = {k: 0 for k in STATES}
    items = []
    for c in rows:
        st = state_of(c, now)
        counts[st] += 1
        if state is not None and st != state:
            continue
        ev = archive_event(c) if st in ("expired", "archived") else None
        items.append({
            "id": c.id, "complaint_code": c.complaint_code, "state": st, "status": c.status_code,
            "part_numbers": sorted({p.part_number for p in c.parts if p.part_number}),
            "part_name": c.part_name, "plant": c.plant, "issues": len(c.parts),
            "notifications": len(c.tafe_notifications) if c.group_key else (1 if c.notification_no else 0),
            "media": len(c.media) + len(c.photos),
            "updated_at": iso(c.updated_at), "archived_at": iso(c.archived_at) if st in ("expired", "archived") else None,
            "archive_reason": ("expired on the TV" if ev.action == "expired" else
                               "not published in time" if ev.action == "auto_archived" else "archived by a person")
                              if ev is not None else ("time on the TV is over" if st == "expired" else None),
            "archive_note": ev.note if ev is not None else None,
            "archive_after": (lambda d: d.isoformat() if d else None)(archive_after(c)),
            "expires_at": iso(expiry_of(c)) if st == "published" else None,
            "can_restore": c.status_code == "archived",
        })
        if len(items) >= limit:
            break
    return {"counts": counts, "items": items}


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
    if not tafe_login.configured(db):
        return {"ok": False, "message": "The TAFE login is not set"}
    run = scheduled_tick(db, budget=_budget())
    return {"ok": True, "run": None if run is None else {"key": run.run_key, "status": run.status}}
