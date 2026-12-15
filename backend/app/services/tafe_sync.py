"""The TAFE sync: reads TAFE Channel, stores notifications, creates / updates complaints, runs the AI steps.

A run is a list of small UNITS (one TAFE search each, then "complaints", then "ai"). Each call works until its time
budget is used (Vercel: a few minutes per call), saves which units are done, and the next call continues. On the PC
there is no budget and a run finishes in one go.

Scheduled runs: one per slot (TAFE_SYNC_TIMES, India time). A slot's run that failed is retried (up to 3 tries,
10 minutes apart) by later ticks of the same slot; an unfinished one is continued.
"""
import json
import logging
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import PUBLISHED, TAFE, Complaint, SyncRun, TafeNotification
from .tafe.client import OutOfTime, TafeClient, TafeLoginError
from .tafe.jsf import SessionExpired, TafeError, clean_lot, norm_notification, parse_date, parse_int
from .tafe_complaints import ai_process, apply_notification, jdump, jload, needs_ai

log = logging.getLogger("tafe_sync")
IST = timezone(timedelta(hours=5, minutes=30))
STALE_MINUTES = 15          # a "running" run without a heartbeat for this long is treated as stopped
RETRY_MINUTES = 10
MAX_TRIES = 3
SLOT_HOURS = 4              # a slot's run may be started / continued / retried this long after its time


class SyncBusy(Exception):
    pass


def now_ist() -> datetime:
    return datetime.now(IST)


# ---------------------------------------------------------------- planning

def windows(date_from: date, date_to: date, days: int) -> list[tuple[date, date]]:
    out, start = [], date_from
    while start <= date_to:
        end = min(date_to, start + timedelta(days=max(1, days) - 1))
        out.append((start, end))
        start = end + timedelta(days=1)
    return out


def plan(date_from: date, date_to: date, plants: list[str]) -> list[dict]:
    s = get_settings()
    units = []
    for a, b in windows(date_from, date_to, s.tafe_window_days):
        for p in plants:
            for level in ("I", "II"):
                units.append({"kind": "tips", "level": level, "plant": p, "from": a.isoformat(), "to": b.isoformat()})
            units.append({"kind": "resp", "plant": p, "from": a.isoformat(), "to": b.isoformat()})
    units.append({"kind": "complaints"})
    if s.tafe_auto_ai:
        units.append({"kind": "ai"})
    return units


def unit_label(u: dict) -> str:
    if u["kind"] == "tips":
        return f"TIPS {u['level']} plant {u['plant']} {u['from']}..{u['to']}"
    if u["kind"] == "resp":
        return f"response times plant {u['plant']} {u['from']}..{u['to']}"
    return u["kind"]


# ---------------------------------------------------------------- runs

def _log(run: SyncRun, msg: str) -> None:
    line = f"{datetime.now(IST).strftime('%d/%m %H:%M:%S')}  {msg}"
    lines = (run.log or "").splitlines()[-400:] + [line]
    run.log = "\n".join(lines)
    log.info("sync %s: %s", run.run_key, msg)


def create_run(db: Session, key: str, trigger: str, date_from: date, date_to: date, plants: list[str],
               admin_id: int | None = None) -> SyncRun:
    run = SyncRun(run_key=key, trigger=trigger, status="partial", tries=1, date_from=date_from, date_to=date_to,
                  plants=",".join(plants), started_by_id=admin_id,
                  progress=jdump({"units": plan(date_from, date_to, plants), "done": [], "failed": {}}),
                  stats=jdump({"listed": 0, "new_notifications": 0, "details_read": 0, "details_failed": 0,
                               "complaints_created": 0, "complaints_updated": 0, "ai_done": 0, "requests": 0}))
    db.add(run)
    db.flush()
    _log(run, f"run created: {date_from.strftime('%d/%m/%Y')} to {date_to.strftime('%d/%m/%Y')}, plants {', '.join(plants)}")
    return run


def busy_run(db: Session) -> SyncRun | None:
    """A run that is working right now (fresh heartbeat)."""
    limit = utcnow() - timedelta(minutes=STALE_MINUTES)
    return db.execute(select(SyncRun).where(SyncRun.status == "running", SyncRun.heartbeat_at > limit)
                      .order_by(SyncRun.id.desc()).limit(1)).scalar_one_or_none()


def claim(db: Session, run_id: int) -> SyncRun:
    """Mark a run as running (row-locked, so two callers can never work on it at once)."""
    run = db.execute(select(SyncRun).where(SyncRun.id == run_id).with_for_update()).scalar_one()
    fresh = run.heartbeat_at > utcnow() - timedelta(minutes=STALE_MINUTES)
    if run.status == "running" and fresh:
        raise SyncBusy("This sync is already running.")
    run.status, run.heartbeat_at = "running", utcnow()
    db.commit()
    return run


def start_manual(db: Session, date_from: date, date_to: date, admin_id: int | None, trigger: str = "manual") -> SyncRun:
    s = get_settings()
    if busy_run(db):
        raise SyncBusy("A TAFE sync is already running. Wait for it to finish.")
    key = f"{trigger}-{datetime.now(IST).strftime('%Y%m%d-%H%M%S-%f')}"
    run = create_run(db, key, trigger, date_from, date_to, s.tafe_plant_list, admin_id)
    db.commit()
    return run


def scheduled_tick(db: Session, now: datetime | None = None, budget: float | None = None) -> SyncRun | None:
    """Called by Vercel Cron and by the PC scheduler. Starts, continues or retries the current slot's run."""
    s = get_settings()
    now = now or now_ist()
    slot = current_slot(now, s.tafe_sync_times)
    if slot is None:
        return None
    key = f"schedule-{slot.strftime('%Y%m%d-%H%M')}"
    run = db.execute(select(SyncRun).where(SyncRun.run_key == key)).scalar_one_or_none()
    if run is None:
        if busy_run(db):
            return None
        to = now.date()
        try:
            run = create_run(db, key, "schedule", to - timedelta(days=s.tafe_sync_days - 1), to, s.tafe_plant_list)
            db.commit()
        except IntegrityError:
            db.rollback()
            return None
    elif run.status == "done":
        return run
    elif run.status == "failed":
        if run.tries >= MAX_TRIES or (run.finished_at and run.finished_at > utcnow() - timedelta(minutes=RETRY_MINUTES)):
            return run
        run.tries += 1
        prog = jload(run.progress, {})
        failed = prog.get("failed", {})
        prog["done"] = [i for i in prog.get("done", []) if str(i) not in failed]
        prog["failed"] = {}
        run.progress, run.status = jdump(prog), "partial"
        _log(run, f"retry {run.tries} of {MAX_TRIES}")
        db.commit()
    try:
        return execute(db, run.id, budget)
    except SyncBusy:
        return run


def current_slot(now: datetime, times: str) -> datetime | None:
    """The latest slot time today that is not in the future and not older than SLOT_HOURS."""
    best = None
    for t in [x.strip() for x in times.split(",") if x.strip()]:
        try:
            hh, mm = (int(v) for v in t.split(":"))
        except ValueError:
            continue
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if at <= now < at + timedelta(hours=SLOT_HOURS) and (best is None or at > best):
            best = at
    return best


# ---------------------------------------------------------------- execution

def execute(db: Session, run_id: int, budget: float | None = None) -> SyncRun:
    """Work on a run until it is finished or the time budget is used. Never raises for TAFE problems."""
    s = get_settings()
    budget = s.sync_budget_seconds() if budget is None else budget
    deadline = None if budget is None else time.monotonic() + budget
    run = claim(db, run_id)
    prog = jload(run.progress, {})
    stats = jload(run.stats, {})
    units, done, failed = prog["units"], set(prog.get("done", [])), prog.get("failed", {})
    client: TafeClient | None = None
    lists: dict = {}

    def save(status: str | None = None, error: str | None = None):
        prog["done"], prog["failed"] = sorted(done), failed
        run.progress, run.stats = jdump(prog), jdump(stats)
        run.heartbeat_at = utcnow()
        if status:
            run.status = status
            if status in ("done", "failed"):
                run.finished_at = utcnow()
        if error is not None:
            run.error = error[:500] or None
        db.commit()

    def note(msg):
        _log(run, msg)

    try:
        for i, u in enumerate(units):
            if i in done:
                continue
            if deadline is not None and deadline - time.monotonic() < 25:
                raise OutOfTime()
            if u["kind"] in ("tips", "resp"):
                if client is None:
                    client = TafeClient(deadline, note)
                    client.login()
                for attempt in (1, 2):
                    try:
                        if u["kind"] == "tips":
                            _unit_tips(db, client, lists, u, stats, note, deadline)
                        else:
                            _unit_resp(db, client, u, stats, note)
                        failed.pop(str(i), None)
                        done.add(i)
                        break
                    except SessionExpired:
                        if attempt == 2:
                            raise
                        note("TAFE session expired, signing in again")
                        lists.clear()
                        client.login()
                    except TafeLoginError:
                        raise
                    except OutOfTime:
                        raise
                    except TafeError as e:
                        failed[str(i)] = str(e)[:300]
                        note(f"{unit_label(u)}: {e}")
                        done.add(i)
                        break
            elif u["kind"] == "complaints":
                _unit_complaints(db, stats, note)
                done.add(i)
            elif u["kind"] == "ai":
                if not _unit_ai(db, stats, note, deadline):
                    raise OutOfTime()
                done.add(i)
            if client:
                stats["requests"] = stats.get("requests", 0) + client.requests
                client.requests = 0
            save()
        tafe_units = [i for i, u in enumerate(units) if u["kind"] in ("tips", "resp")]
        all_failed = tafe_units and all(str(i) in failed for i in tafe_units)
        if all_failed:
            note("finished: every TAFE search failed")
            save("failed", "Every TAFE search failed: " + next(iter(failed.values()), ""))
        else:
            note(f"finished ({len(failed)} search(es) had problems)" if failed else "finished")
            save("done", "; ".join(list(failed.values())[:2]) if failed else "")
    except OutOfTime:
        note("time for this call is used up; the sync continues in the next call")
        save("partial")
    except TafeLoginError as e:
        note(str(e))
        save("failed", str(e))
    except Exception as e:  # noqa: BLE001 - a broken run must never stay "running"
        db.rollback()
        log.exception("sync %s crashed", run.run_key)
        run = db.get(SyncRun, run_id)
        _log(run, f"stopped by an unexpected error: {type(e).__name__}: {str(e)[:200]}")
        run.status, run.finished_at, run.heartbeat_at = "failed", utcnow(), utcnow()
        run.error = f"Unexpected error: {type(e).__name__}"
        db.commit()
    finally:
        if client:
            client.close()
    from .realtime import hub
    hub.notify_changed()
    return run


def _store_row(db: Session, level: str, row, stats) -> tuple[TafeNotification, bool]:
    c = row.cells
    n = db.execute(select(TafeNotification).where(TafeNotification.notification_no == row.notification_no)
                   ).scalar_one_or_none()
    new = n is None
    if new:
        n = TafeNotification(notification_no=row.notification_no)
        db.add(n)
        db.flush()   # the session does not autoflush: make the new row visible to the next lookup
        stats["new_notifications"] = stats.get("new_notifications", 0) + 1
    old_status = n.status
    n.tips_level = level
    n.notification_type = (c.get("notification_type") or n.notification_type or "")[:8] or None
    n.notification_date = parse_date(c.get("notification_date")) or n.notification_date
    n.part_number = c.get("part_number") or n.part_number
    n.part_desc = (c.get("part_desc") or n.part_desc or "")[:300] or None
    n.plant = c.get("plant") or n.plant
    q = parse_int(c.get("qty"))
    n.qty = q if q is not None else n.qty
    n.uom = c.get("uom") or n.uom
    n.lot_no = clean_lot(c.get("lot_no")) or n.lot_no
    n.rejection_type = c.get("rejection_type") or n.rejection_type
    n.status = c.get("status") or None
    n.last_seen_at = utcnow()
    s = get_settings()
    stale = n.details_fetched_at is None or (
        n.details_fetched_at < utcnow() - timedelta(days=s.tafe_details_refresh_days)
        and "close" not in (n.status or "").lower())
    no_text = not jload(n.defect_texts, [])   # e.g. an earlier read failed: always try again
    needs = new or stale or no_text or (old_status or "") != (n.status or "")
    return n, needs


def _unit_tips(db, client, lists, u, stats, note, deadline):
    from .tafe.reader import TipsList
    level = u["level"]
    lst = lists.get(level)
    if lst is None:
        lst = lists[level] = TipsList(client, level)
    search = lst.run_search(date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"])
    stats["listed"] = stats.get("listed", 0) + len(search.rows)
    pending = []
    for row in search.rows:
        n, needs = _store_row(db, level, row, stats)
        if needs:
            pending.append((row, n))
    db.commit()
    extra = f" (TAFE listed {search.duplicates} of them more than once)" if search.duplicates else ""
    note(f"{unit_label(u)}: {len(search.rows)} notification(s){extra}, {len(pending)} need details")
    for k, (row, n) in enumerate(pending):
        client.check_time(40)
        if level == "II" and lst.stale:
            lst.run_search(search.date_from, search.date_to, search.plant)
            fresh = {r.notification_no: r for r in lst.search.rows}
            row = fresh.get(row.notification_no, row)
        try:
            d = lst.details(row)
        except SessionExpired:
            raise
        except TafeError as e:
            n.details_error = str(e)[:300]
            stats["details_failed"] = stats.get("details_failed", 0) + 1
            note(f"details of {n.notification_no}: {e}")
            db.commit()
            continue
        defects = [x for x in (d.get("defects") or []) if x]
        if not defects:
            n.details_error = "TAFE's details had no defect text"
            stats["details_failed"] = stats.get("details_failed", 0) + 1
            note(f"details of {n.notification_no}: no defect text found on the page")
            db.commit()
            continue
        n.defect_texts = jdump(defects)
        if n.qty is None:
            n.qty = parse_int(d.get("received_qty") or d.get("lot_size"))
        if jload(n.detail, {}).get("_dismissed"):
            d["_dismissed"] = True
        n.detail = jdump(d)
        n.details_fetched_at, n.details_error = utcnow(), None
        stats["details_read"] = stats.get("details_read", 0) + 1
        db.commit()


def _unit_resp(db, client, u, stats, note):
    from .tafe.reader import read_response_times
    data = read_response_times(client, date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"])
    if not data:
        note(f"{unit_label(u)}: no rows")
        return
    rows = db.execute(select(TafeNotification).where(TafeNotification.notification_no.in_(list(data)))).scalars().all()
    for n in rows:
        info = data[n.notification_no]
        n.priority_type = info.get("priority_type") or n.priority_type
        n.resp_days = jdump({k: v for k, v in info.items() if k.startswith("days_")})
    db.commit()
    note(f"{unit_label(u)}: {len(data)} row(s)")


def _unit_complaints(db, stats, note):
    rows = db.execute(select(TafeNotification)).scalars().all()
    oldest = date.today() - timedelta(days=get_settings().tafe_complaint_days)
    made = updated = 0
    touched_published = False
    for n in rows:
        if n.complaint_id is None and (not n.part_number or not n.notification_date or n.notification_date < oldest
                                       or jload(n.detail, {}).get("_dismissed")):
            continue   # old (history only) or deleted on purpose
        c = db.get(Complaint, n.complaint_id) if n.complaint_id else None
        if c is not None and c.tafe_synced_at and n.updated_at and n.updated_at <= c.tafe_synced_at:
            continue
        c, created, changed = apply_notification(db, n)
        if created:
            made += 1
        elif changed:
            updated += 1
            touched_published |= c.status_code == PUBLISHED
        db.commit()
    stats["complaints_created"] = stats.get("complaints_created", 0) + made
    stats["complaints_updated"] = stats.get("complaints_updated", 0) + updated
    note(f"complaints: {made} created, {updated} updated")


def _unit_ai(db, stats, note, deadline) -> bool:
    """True when every complaint that waits for AI was processed (False: out of time, continue later)."""
    from .translator import ai_status
    if not ai_status()["available"]:
        note("AI steps skipped: AI is not available (check ANTHROPIC_API_KEY / AI_TRANSLATION_ENABLED)")
        return True
    rows = db.execute(select(Complaint).where(Complaint.source == TAFE)).scalars().all()
    if get_settings().ai_estimate_description:
        from .description_estimate import estimate_for_complaint, needs_estimate
        made = 0
        for c in rows:
            if not needs_estimate(c):
                continue
            if deadline is not None and deadline - time.monotonic() < 90:
                return False
            warnings = estimate_for_complaint(db, c)
            db.commit()
            made += 1
            for w in warnings:
                note(f"{c.complaint_code}: {w}")
        if made:
            stats["estimated"] = stats.get("estimated", 0) + made
            note(f"AI: {made} probable defect description(s) written from history (TAFE text not available)")
    # Descriptions written by the older one-sentence prompts: rewrite them with the fuller explanation
    from .tafe_complaints import needs_upgrade
    for c in rows:
        if needs_upgrade(c):
            v = jload(c.tafe_values, {})
            v["_ai_pending"] = True
            c.tafe_values = jdump(v)
    if get_settings().ai_estimate_description:
        from .description_estimate import estimate_for_complaint, needs_upgrade as estimate_upgrade
        redone = 0
        for c in rows:
            if not estimate_upgrade(c):
                continue
            if deadline is not None and deadline - time.monotonic() < 90:
                db.commit()
                return False
            for w in estimate_for_complaint(db, c):
                note(f"{c.complaint_code}: {w}")
            db.commit()
            redone += 1
        if redone:
            note(f"AI: {redone} probable description(s) rewritten with a fuller explanation")
    db.commit()
    waiting = [c for c in rows if needs_ai(c)]
    for c in waiting:
        if deadline is not None and deadline - time.monotonic() < 60:
            return False
        warnings = ai_process(db, c)
        db.commit()
        stats["ai_done"] = stats.get("ai_done", 0) + 1
        for w in warnings:
            note(f"{c.complaint_code}: {w}")
    if waiting:
        note(f"AI: {len(waiting)} complaint(s) tidied and translated")
    if get_settings().tafe_auto_root_cause:
        made = 0
        for c in rows:
            if not needs_root_cause(db, c):
                continue
            if deadline is not None and deadline - time.monotonic() < 120:
                return False
            ok, msg = draft_root_cause(db, c)
            db.commit()
            made += ok
            if msg:
                note(f"{c.complaint_code}: {msg}")
        if made:
            stats["root_causes"] = stats.get("root_causes", 0) + made
            note(f"AI: {made} root-cause suggestion(s) drafted")
    return True


def needs_root_cause(db: Session, c: Complaint) -> bool:
    """A TAFE complaint still in draft, with a real description, that never had a root-cause suggestion."""
    from ..models import RootCauseDraft
    vals = jload(c.tafe_values, {})
    if vals.get("_rca_tried") or c.status_code == "archived" or not c.parts:
        return False
    if (c.parts[0].description or "").startswith("[Waiting"):
        return False
    return not db.execute(select(RootCauseDraft.id).where(RootCauseDraft.complaint_id == c.id).limit(1)).first()


def draft_root_cause(db: Session, c: Complaint) -> tuple[bool, str | None]:
    from ..models import RootCauseDraft
    from .root_cause import generate
    from .translator import TranslationError
    vals = jload(c.tafe_values, {})
    vals["_rca_tried"] = True
    c.tafe_values = jdump(vals)
    part = c.parts[0]
    try:
        content, evidence, model = generate(db, c, part)
    except (TranslationError, ValueError) as e:
        return False, f"root-cause suggestion not made ({getattr(e, 'message', str(e))})"
    db.add(RootCauseDraft(complaint_id=c.id, part_id=part.id, content=jdump(content), evidence=jdump(evidence),
                          model_name=model))
    from .lifecycle import record_event
    record_event(db, c, "root_cause_drafted", None, note="AI root-cause suggestion made automatically after the TAFE sync")
    return True, None


def run_json(run: SyncRun) -> dict:
    prog = jload(run.progress, {})
    units = prog.get("units", [])
    return {
        "id": run.id, "run_key": run.run_key, "trigger": run.trigger, "status": run.status, "tries": run.tries,
        "date_from": run.date_from.isoformat(), "date_to": run.date_to.isoformat(), "plants": run.plants.split(","),
        "units_total": len(units), "units_done": len(prog.get("done", [])),
        "problems": [{"unit": unit_label(units[int(k)]) if int(k) < len(units) else k, "message": v}
                     for k, v in prog.get("failed", {}).items()],
        "stats": jload(run.stats, {}), "error": run.error,
        "log": (run.log or "").splitlines()[-200:],
        "started_at": run.started_at.isoformat(timespec="seconds") + "Z",
        "heartbeat_at": run.heartbeat_at.isoformat(timespec="seconds") + "Z",
        "finished_at": run.finished_at.isoformat(timespec="seconds") + "Z" if run.finished_at else None,
    }
