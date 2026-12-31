"""The TAFE sync: reads TAFE Channel, stores notifications, creates / updates complaints, runs the AI steps.

A run is a list of small UNITS (one TAFE search each, then "complaints", then "ai"). Each call works until its time
budget is used (Vercel: a few minutes per call), saves which units are done, and the next call continues. On the PC
there is no budget and a run finishes in one go.

Scheduled runs (Auto Sync): one per slot (TAFE_SYNC_TIMES, India time), and each reads ONLY YESTERDAY's
notifications (the previous calendar day in India, not the last 24 hours). A slot's run that failed, or finished
with some searches failed ("incomplete"), is retried (up to 3 tries, 10 minutes apart) by later ticks of the same
slot; only the failed searches are read again. An unfinished run is continued.
Manual runs (Sync now, the PC script) read whatever dates the person asks for.

A run only creates / updates complaints and runs the AI for notifications of ITS OWN dates (or listed by it), so a
yesterday-only run never touches older records.
"""
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import event, inspect as sa_inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..db import utcnow
from ..models import PUBLISHED, TAFE, AppSetting, Complaint, SyncRun, TafeNotification
from . import tafe_login
from .tafe.client import OutOfTime, TafeClient, TafeLoginError, TafeRejected
from .tafe.jsf import SessionExpired, TafeError, clean_lot, norm_notification, parse_date, parse_int
from .tafe_complaints import LABELS, ai_process, apply_notification, jdump, jload, locked, needs_ai, unchanged, values_from

log = logging.getLogger("tafe_sync")
IST = timezone(timedelta(hours=5, minutes=30))
STALE_MINUTES = 15          # a "running" run without a heartbeat for this long is treated as stopped
RETRY_MINUTES = 10
MAX_TRIES = 3
SLOT_HOURS = 4              # a slot's run may be started / continued / retried this long after its time
UNIT_TRIES = max(1, int(os.environ.get("TAFE_UNIT_TRIES", "2")))   # tries per failing TAFE search in one call (1: no retry)
SESSION_KEEP_SECONDS = 600  # an unfinished run keeps its signed-in TAFE session this long for its next call
PROGRESS_SECONDS = 2.0      # the live progress is saved at most this often while details are read
RETRYABLE = ("failed", "incomplete")
# Date checks for manual syncs and previews (scheduled runs always read yesterday only)
LARGE_SYNC_DAYS = 31              # a longer range needs a second, explicit confirmation
OLD_SYNC_DAYS = 400               # so does a start date further back than this (an old backfill)
MAX_SYNC_DAYS = 1200              # never more in one run
MIN_SYNC_DATE = date(2010, 1, 1)  # earlier dates are refused as typing mistakes
MAX_FUTURE_YEARS = 5              # an end date later than 31/12 of this year + 5 is refused as a typing mistake
                                  # (a near-future date is harmless: TAFE simply has no notifications for it)
LOCK_KEY = "tafe_sync_start_lock"  # app_settings row locked while a manual sync is started (no two at once)
PREVIEW_ITEMS = 1000              # at most this many notifications are listed in a preview answer
PLANT_NAMES = {"1000": "Madurai K Patti", "1030": "Doddaballapur"}


class SyncBusy(Exception):
    pass


class RangeError(ValueError):
    """The dates of a manual sync / preview are invalid (shown to the person as it is)."""


def check_range(date_from: date, date_to: date, today: date | None = None) -> dict:
    """Check the dates of a manual sync or preview. Raises RangeError for impossible / mistyped dates; returns what
    needs the extra confirmation: a long range (> LARGE_SYNC_DAYS) or an old start (> OLD_SYNC_DAYS ago).
    Real historical backfills stay possible: they only need that explicit confirmation."""
    today = today or now_ist().date()
    if date_from > date_to:
        raise RangeError("The start date is after the end date.")
    if date_from < MIN_SYNC_DATE:
        raise RangeError(f"The start date {date_from.strftime('%d/%m/%Y')} is before {MIN_SYNC_DATE.strftime('%d/%m/%Y')}."
                         " Check the year.")
    if date_to > date(today.year + MAX_FUTURE_YEARS, 12, 31):
        raise RangeError(f"The end date {date_to.strftime('%d/%m/%Y')} is too far in the future. Check the year.")
    days = (date_to - date_from).days + 1
    if days > MAX_SYNC_DAYS:
        raise RangeError(f"{days} days is more than one sync may read ({MAX_SYNC_DAYS} days). Split it into parts.")
    large, old = days > LARGE_SYNC_DAYS, (today - date_from).days > OLD_SYNC_DAYS
    reasons = []
    if large:
        reasons.append(f"it reads {days} days (more than {LARGE_SYNC_DAYS}), which takes a long time and many TAFE requests")
    if old:
        reasons.append(f"it starts on {date_from.strftime('%d/%m/%Y')}, more than {OLD_SYNC_DAYS} days ago "
                       "(every notification found becomes a draft complaint)")
    return {"days": days, "large": large or old, "long": large, "old": old, "reasons": reasons}


def now_ist() -> datetime:
    return datetime.now(IST)


def yesterday_ist(now: datetime | None = None) -> date:
    """The previous CALENDAR day in India (Asia/Kolkata, UTC+5:30, no daylight saving).
    15/12 07:30 India time -> 14/12, also 01/01 -> 31/12 and 01/03 -> 28/02 (29/02 in a leap year).
    A time without a zone is taken as India time."""
    now = now or now_ist()
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    return now.astimezone(IST).date() - timedelta(days=1)


def _ddmmyyyy(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def plant_name(code: str) -> str:
    return f"{PLANT_NAMES[code]} {code}" if code in PLANT_NAMES else f"plant {code}"


# ---------------------------------------------------------------- signed-in sessions kept between calls

_SESSIONS: dict[int, dict] = {}
_SESSIONS_LOCK = threading.Lock()


def _take_session(run_id: int) -> dict | None:
    """The TAFE session this run used in its previous call (cookies, open lists), if it is recent."""
    now = time.monotonic()
    with _SESSIONS_LOCK:
        for key, s in list(_SESSIONS.items()):
            if now - s["at"] > SESSION_KEEP_SECONDS:
                _SESSIONS.pop(key)["client"].close()
        return _SESSIONS.pop(run_id, None)


def _keep_session(run_id: int, client: TafeClient, lists: dict) -> None:
    with _SESSIONS_LOCK:
        _SESSIONS[run_id] = {"client": client, "lists": lists, "at": time.monotonic()}


def forget_sessions() -> None:
    """Close every kept TAFE session (the login was changed: the next call signs in with the new one)."""
    with _SESSIONS_LOCK:
        for s in _SESSIONS.values():
            s["client"].close()
        _SESSIONS.clear()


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
    if s.tafe_auto_ai or s.auto_translate:   # AI tidy-up, and/or Hindi + Tamil for new or changed English
        units.append({"kind": "ai"})
    return units


def unit_label(u: dict) -> str:
    if u["kind"] in ("tips", "resp"):
        dates = _ddmmyyyy(u["from"]) if u["from"] == u["to"] else f"{_ddmmyyyy(u['from'])} to {_ddmmyyyy(u['to'])}"
        what = f"TIPS {u['level']}" if u["kind"] == "tips" else "Response times"
        return f"{what}, {plant_name(u['plant'])}, {dates}"
    return {"complaints": "Complaints", "ai": "AI steps"}.get(u["kind"], u["kind"])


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


def busy_run(db: Session, exclude: int | None = None) -> SyncRun | None:
    """A run that is working right now (fresh heartbeat): running, or a manual run between two of its calls
    (status partial, the Sync page continues it), so a second manual sync can never overlap it."""
    limit = utcnow() - timedelta(minutes=STALE_MINUTES)
    q = select(SyncRun).where(SyncRun.heartbeat_at > limit,
                              (SyncRun.status == "running") | ((SyncRun.status == "partial") & (SyncRun.trigger != "schedule")))
    if exclude is not None:
        q = q.where(SyncRun.id != exclude)
    return db.execute(q.order_by(SyncRun.id.desc()).limit(1)).scalar_one_or_none()


def _lock_starts(db: Session) -> None:
    """Row lock (SELECT ... FOR UPDATE on one app_settings row) held until the caller commits: two requests that
    start a sync at the same moment are handled one after the other, so the second sees the first one's run.
    The lock is the FIRST statement of a new transaction: with MySQL's REPEATABLE READ, a read made earlier in the
    same transaction would otherwise hide the run the other request has just created."""
    if db.get(AppSetting, LOCK_KEY) is None:
        try:
            db.add(AppSetting(key=LOCK_KEY, value="row locked while a TAFE sync is being started"))
            db.commit()
        except IntegrityError:
            db.rollback()   # created by a concurrent request
    db.commit()             # end any earlier transaction: the next statement starts a fresh one
    db.execute(select(AppSetting).where(AppSetting.key == LOCK_KEY).with_for_update()).scalar_one()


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
    """Create a manual run. The check "is a sync running?" and the creation happen under one row lock, so two
    simultaneous requests can never both start one."""
    s = get_settings()
    _lock_starts(db)
    try:
        other = busy_run(db)
        if other:
            raise SyncBusy(f"A TAFE sync is already running (started {other.started_at:%d/%m %H:%M} UTC). "
                           "Wait for it to finish, or continue it from Recent syncs.")
        key = f"{trigger}-{datetime.now(IST).strftime('%Y%m%d-%H%M%S-%f')}"
        run = create_run(db, key, trigger, date_from, date_to, s.tafe_plant_list, admin_id)
        db.commit()   # releases the lock
    except BaseException:
        db.rollback()
        raise
    return run


def scheduled_tick(db: Session, now: datetime | None = None, budget: float | None = None) -> SyncRun | None:
    """Called by Vercel Cron and by the PC scheduler. Starts, continues or retries the current slot's run."""
    s = get_settings()
    now = now or now_ist()
    now = now.replace(tzinfo=IST) if now.tzinfo is None else now.astimezone(IST)
    slot = current_slot(now, s.tafe_sync_times, s.tafe_sync_weekday)
    if slot is None:
        return None
    key = f"schedule-{slot.strftime('%Y%m%d-%H%M')}"
    run = db.execute(select(SyncRun).where(SyncRun.run_key == key)).scalar_one_or_none()
    if (run is None or run.status != "done") and tafe_login.paused(db):
        log.warning("Auto Sync is paused: TAFE refused the saved login. Change it on the TAFE sync page.")
        return run   # trying the same wrong password again could lock the TAFE account
    if run is None:
        if busy_run(db):
            return None
        frm, to = scheduled_range(now)
        try:
            run = create_run(db, key, "schedule", frm, to, s.tafe_plant_list)
            if weekday_number(s.tafe_sync_weekday) is None:
                _log(run, f"Auto Sync: yesterday only, {to.strftime('%d/%m/%Y')} (India time)")
            else:
                _log(run, f"Weekly Auto Sync: {frm.strftime('%d/%m/%Y')} to {to.strftime('%d/%m/%Y')} (India time)")
            db.commit()
        except IntegrityError:
            db.rollback()
            return None
    elif run.status == "done":
        return run
    elif run.status in RETRYABLE:
        if run.tries >= MAX_TRIES or (run.finished_at and run.finished_at > utcnow() - timedelta(minutes=RETRY_MINUTES)):
            return run
        reopen_failed(run)
        _log(run, f"retry {run.tries} of {MAX_TRIES}")
        db.commit()
    try:
        return execute(db, run.id, budget)
    except SyncBusy:
        return run


def reopen_failed(run: SyncRun) -> None:
    """Retry a failed / incomplete run: the searches that failed are read again, and the complaint and AI steps run
    again afterwards (so what the retried searches find also becomes complaints). Searches that worked are kept."""
    prog = jload(run.progress, {})
    failed, units = prog.get("failed", {}), prog.get("units", [])
    prog["done"] = [i for i in prog.get("done", [])
                    if str(i) not in failed and i < len(units) and units[i]["kind"] in ("tips", "resp")]
    prog["failed"] = {}
    run.progress, run.status, run.error = jdump(prog), "partial", None
    run.tries += 1


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def weekday_number(day: str | None) -> int | None:
    """0 (Monday) .. 6 (Sunday) for TAFE_SYNC_WEEKDAY; None: every day."""
    d = (day or "").strip().lower()[:3]
    return WEEKDAYS.index(d) if d in WEEKDAYS else None


def scheduled_range(now: datetime) -> tuple[date, date]:
    """The dates an Auto Sync started at `now` (India time) reads. Weekly: the last TAFE_WEEKLY_DAYS days up to and
    including today (8: from last week's sync day, so nothing posted after last week's run is missed; notifications
    read twice are recognised and never counted twice). Daily (no weekday set): yesterday only."""
    s = get_settings()
    if weekday_number(s.tafe_sync_weekday) is None:
        day = yesterday_ist(now)
        return day, day
    today = now.astimezone(IST).date()
    return today - timedelta(days=s.tafe_weekly_days - 1), today


def next_scheduled(now: datetime | None = None) -> datetime | None:
    """When the next Auto Sync slot starts (India time)."""
    s = get_settings()
    now = (now or now_ist()).astimezone(IST)
    times = []
    for t in [x.strip() for x in s.tafe_sync_times.split(",") if x.strip()]:
        try:
            hh, mm = (int(v) for v in t.split(":"))
            times.append((hh, mm))
        except ValueError:
            continue
    want = weekday_number(s.tafe_sync_weekday)
    for add in range(0, 8):
        day = now + timedelta(days=add)
        if want is not None and day.weekday() != want:
            continue
        for hh, mm in sorted(times):
            at = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if at > now:
                return at
    return None


def current_slot(now: datetime, times: str, weekday: str | None = None) -> datetime | None:
    """The latest slot time today that is not in the future and not older than SLOT_HOURS (only on the weekday,
    when one is set)."""
    want = weekday_number(weekday)
    if want is not None and now.weekday() != want:
        return None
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
    """Work on a run until it is finished or the time budget is used. Never raises for TAFE problems.

    Each TAFE search is one unit. A failing search is tried again once (after the session expired: signed in again,
    up to twice); if it still fails it is recorded as FAILED with TAFE's message and the other searches go on.
    A failed search is never counted as "no rows"."""
    s = get_settings()
    budget = s.sync_budget_seconds() if budget is None else budget
    deadline = None if budget is None else time.monotonic() + budget
    run = claim(db, run_id)
    prog = jload(run.progress, {})
    stats = jload(run.stats, {})
    units, done, failed = prog["units"], set(prog.get("done", [])), prog.get("failed", {})
    results = prog.setdefault("results", {})
    seen = set(prog.get("seen", []))   # notification numbers this run's searches listed
    kept = _take_session(run_id)
    client: TafeClient | None = kept["client"] if kept else None
    lists: dict = kept["lists"] if kept else {}
    last_save = [0.0]

    def save(status: str | None = None, error: str | None = None):
        prog["done"], prog["failed"], prog["seen"] = sorted(done), failed, sorted(seen)
        if "first_unit" in prog or "outcomes" in prog:   # runs from 16/12/2026: totals from per-notification records
            stats.update(run_totals(prog))
        run.progress, run.stats = jdump(prog), jdump(stats)
        run.heartbeat_at = utcnow()
        if status:
            run.status = status
            if status in ("done", "failed", "incomplete"):
                run.finished_at = utcnow()
                prog.pop("current", None)
                run.progress = jdump(prog)
        if error is not None:
            run.error = error[:500] or None
        db.commit()
        last_save[0] = time.monotonic()

    def note(msg):
        _log(run, msg)

    def progress(text: str):
        """Live progress for the Sync page (saved at most every PROGRESS_SECONDS)."""
        prog["current"] = text
        if client:
            stats["requests"] = stats.get("requests", 0) + client.requests
            client.requests = 0
        if time.monotonic() - last_save[0] >= PROGRESS_SECONDS:
            save()

    if client:
        client.deadline, client.note = deadline, note
        note("continuing with the TAFE session of the previous call")
    status = "partial"
    try:
        for i, u in enumerate(units):
            if i in done:
                continue
            if deadline is not None and deadline - time.monotonic() < 25:
                raise OutOfTime()
            label = unit_label(u)
            prog["current"] = label
            save()
            if u["kind"] in ("tips", "resp"):
                if client is None:
                    client = TafeClient(deadline, note, tafe_login.current(db))
                if not client.logged_in:
                    client.login()
                    tafe_login.note_accepted(db)
                expired = errors = 0
                while True:
                    try:
                        if u["kind"] == "tips":
                            results[str(i)] = _unit_tips(db, client, lists, u, stats, note, progress, seen, i, prog)
                        else:
                            results[str(i)] = _unit_resp(db, client, lists, u, stats, note)
                        failed.pop(str(i), None)
                        done.add(i)
                        bad = results[str(i)].get("details_unreadable") or 0
                        if bad:
                            # Some details could not be read (e.g. TAFE showed an empty page): the search is reported
                            # as FAILED with its counts, so Retry reads those details again. Those notifications get
                            # no complaint until their details are read (see _unit_complaints).
                            msg = (f"{bad} of {results[str(i)].get('details_needed', bad)} details could not be read "
                                   "(empty or unexpected TAFE page)")
                            failed[str(i)] = msg
                            results[str(i)]["error"] = msg
                            note(f"{label}: FAILED - {msg}")
                        break
                    except (TafeLoginError, OutOfTime):
                        raise
                    except SessionExpired as e:
                        db.rollback()
                        lists.clear()
                        expired += 1
                        if expired > 2:
                            _fail_unit(i, u, e, failed, done, results, note)
                            client.logged_in = False   # the next search signs in again
                            break
                        note("TAFE session expired, signing in again")
                        client.login()
                    except TafeError as e:
                        db.rollback()
                        lists.pop(u.get("level") if u["kind"] == "tips" else "resp_form", None)   # open it again
                        errors += 1
                        if errors >= UNIT_TRIES:
                            _fail_unit(i, u, e, failed, done, results, note)
                            break
                        note(f"{label}: {e} Trying this search once more.")
            elif u["kind"] == "complaints":
                res = _unit_complaints(db, run, stats, note, deadline)
                prog["outcomes"] = merge_outcomes(prog.get("outcomes", {}), res.pop("outcomes"))
                complete = res.pop("complete", True)
                prog["auto_deleted_nos"] = sorted(set(prog.get("auto_deleted_nos", [])) | set(res.pop("auto_deleted_nos", [])))
                results[str(i)] = res
                # grouping figures of the whole run, from its final outcomes (consistent after a retry)
                from .tafe_groups import grouping_totals
                for k in ("_made_complaints", "_made_parts"):
                    prog[k] = sorted(set(prog.get(k, [])) | set(stats.pop(k, [])))
                stats.update(grouping_totals(db, prog["outcomes"], prog["_made_complaints"], prog["_made_parts"]))
                if not complete:
                    save()
                    raise OutOfTime()
                t = run_totals(prog)
                note(f"run totals: {t['complaints_considered']} notification(s) considered: "
                     f"{t['complaints_created']} created, {t['complaints_updated']} updated, "
                     f"{t['complaints_unchanged']} unchanged, {t['complaints_skipped']} skipped, "
                     f"{t['complaints_failed']} failed to save")
                done.add(i)
            elif u["kind"] == "ai":
                if not _unit_ai(db, run, stats, note, deadline, progress):
                    raise OutOfTime()
                done.add(i)
            if client:
                stats["requests"] = stats.get("requests", 0) + client.requests
                client.requests = 0
            save()
        tafe_units = [i for i, u in enumerate(units) if u["kind"] in ("tips", "resp")]
        bad = [i for i in tafe_units if str(i) in failed]
        if tafe_units and len(bad) == len(tafe_units):
            note("finished: every TAFE search failed")
            status = "failed"
            save("failed", "Every TAFE search failed: " + next(iter(failed.values()), ""))
        elif bad:
            names = "; ".join(f"{unit_label(units[i])}: {failed[str(i)]}" for i in bad)
            note(f"finished, but {len(bad)} of {len(tafe_units)} TAFE search(es) FAILED (not counted as zero rows): {names}")
            status = "incomplete"
            save("incomplete", f"{len(bad)} of {len(tafe_units)} TAFE searches failed. {names}")
        else:
            note("finished")
            status = "done"
            save("done", "")
    except OutOfTime:
        note("time for this call is used up; the sync continues in the next call")
        save("partial")
    except TafeLoginError as e:
        note(str(e))
        if isinstance(e, TafeRejected):   # Auto Sync waits until the login is changed (see tafe_login.paused)
            tafe_login.note_rejected(db, tafe_login.Login(client._user, client._password))   # the login really used
        status = "failed"
        save("failed", str(e))
    except Exception as e:  # noqa: BLE001 - a broken run must never stay "running"
        db.rollback()
        log.exception("sync %s crashed", run.run_key)
        status = "failed"
        run = db.get(SyncRun, run_id)
        _log(run, f"stopped by an unexpected error: {type(e).__name__}: {str(e)[:200]}")
        run.status, run.finished_at, run.heartbeat_at = "failed", utcnow(), utcnow()
        run.error = f"Unexpected error: {type(e).__name__}"
        db.commit()
    finally:
        if client:
            if status == "partial" and client.logged_in:
                _keep_session(run_id, client, lists)   # the next call goes on without signing in again
            else:
                client.close()
    from .realtime import hub
    hub.notify_changed()
    return run


NO_DEFECT_TEXT = "TAFE's details had no defect text"   # the page WAS read; TAFE itself has no text (not a failure of the page)


def _fail_unit(i, u, error, failed, done, results, note):
    msg = str(error)[:300]
    failed[str(i)] = msg
    results[str(i)] = {"error": msg}
    done.add(i)
    note(f"{unit_label(u)}: FAILED - {msg}")


def _chunks(items: list, size: int = 500):
    for k in range(0, len(items), size):
        yield items[k:k + size]


def _store_row(db: Session, level: str, row, stats, n: TafeNotification | None) -> tuple[TafeNotification, bool]:
    """Save one list row. `n`: its stored notification (None: new). Returns (notification, needs its details)."""
    c = row.cells
    new = n is None
    if new:
        n = TafeNotification(notification_no=row.notification_no)
        db.add(n)
        stats["new_notifications"] = stats.get("new_notifications", 0) + 1
    old_status = n.status
    _apply_row(n, level, c)
    n.last_seen_at = utcnow()
    return n, _needs_details(n, new, old_status)


def _apply_row(n: TafeNotification, level: str, c: dict) -> None:
    """Copy one TAFE list row onto a notification (a stored one in a sync, an unsaved copy in a preview)."""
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


def _needs_details(n: TafeNotification, new: bool, old_status: str | None) -> bool:
    s = get_settings()
    stale = n.details_fetched_at is None or (
        n.details_fetched_at < utcnow() - timedelta(days=s.tafe_details_refresh_days)
        and "close" not in (n.status or "").lower())
    no_text = not jload(n.defect_texts, [])   # e.g. an earlier read failed: always try again
    return new or stale or no_text or (old_status or "") != (n.status or "")


def _unit_tips(db, client, lists, u, stats, note, progress, seen: set, i: int | None = None,
               track: dict | None = None) -> dict:
    """One TIPS search. `track` (the run's progress) records, per notification number, the search that listed it
    first ("first_unit") and whether THIS run created it ("new_nos"), so the run's totals count every notification
    once even when a search is tried again or retried later."""
    from .tafe.reader import TipsList
    level, label = u["level"], unit_label(u)
    lst = lists.get(level)
    if lst is None:
        lst = lists[level] = TipsList(client, level)
    search = lst.run_search(date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"])
    retried_before = lst.detail_retries
    nos = [r.notification_no for r in search.rows]
    seen.update(nos)
    track = {} if track is None else track
    first = track.setdefault("first_unit", {})
    for no in nos:
        first.setdefault(no, i)
    repeats = sum(1 for no in nos if first[no] != i)   # already listed by another search of this run
    stored = {}
    for part in _chunks(nos):   # one query for the whole page of results instead of one per row
        stored.update({n.notification_no: n for n in db.execute(
            select(TafeNotification).where(TafeNotification.notification_no.in_(part))).scalars()})
    pending = []
    new_nos = set(track.get("new_nos", []))
    for row in search.rows:
        n, needs = _store_row(db, level, row, stats, stored.get(row.notification_no))
        if row.notification_no not in stored:
            new_nos.add(row.notification_no)
        stored[row.notification_no] = n
        if needs:
            pending.append((row, n))
    db.commit()
    track["new_nos"] = sorted(new_nos)
    mine = [no for no in nos if first[no] == i]
    new = sum(1 for no in mine if no in new_nos)
    existing = len(mine) - new
    extra = f" (TAFE listed {search.duplicates} of them more than once; each is stored once)" if search.duplicates else ""
    also = f", {repeats} already listed by another search" if repeats else ""
    note(f"{label}: {len(search.rows)} notification(s) found{extra}, {new} new, {existing} existing{also}, "
         f"{len(pending)} need details")
    read = bad = unreadable = 0
    for k, (row, n) in enumerate(pending):
        client.check_time(40)
        progress(f"{label}: details {k + 1} of {len(pending)}")
        try:
            d = lst.details(row)
        except SessionExpired:
            raise
        except TafeError as e:
            n.details_error = str(e)[:300]
            stats["details_failed"] = stats.get("details_failed", 0) + 1
            bad += 1
            unreadable += 1
            note(f"details of {n.notification_no}: {e}")
            db.commit()
            continue
        defects = [x for x in (d.get("defects") or []) if x]
        if not defects:
            n.details_error = NO_DEFECT_TEXT
            stats["details_failed"] = stats.get("details_failed", 0) + 1
            bad += 1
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
        read += 1
        db.commit()
    retried = lst.detail_retries - retried_before
    if pending:
        note(f"{label}: details read for {read} of {len(pending)}" + (f", {bad} could not be read" if bad else "")
             + (f" ({retried} read a second time after an empty or wrong TAFE page)" if retried else ""))
    # counted only when the whole search finished, so a search tried again (session expired) is not counted twice
    stats["listed"] = stats.get("listed", 0) + len(search.rows)
    # found = new + existing + repeats; "duplicates" are extra rows TAFE showed for the same notification
    return {"found": len(search.rows), "new": new, "existing": existing, "repeats": repeats,
            "details_needed": len(pending), "details_read": read,
            "details_failed": bad, "details_unreadable": unreadable, "details_retried": retried,
            "duplicates": search.duplicates}


def _unit_resp(db, client, lists, u, stats, note) -> dict:
    from .tafe.reader import OTHER_VENDORS, read_response_times
    data = read_response_times(client, date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"],
                               cache=lists)
    others = data.pop(OTHER_VENDORS, 0)
    other_note = f" ({others} row(s) of other vendor codes ignored)" if others else ""
    if not data:
        note(f"{unit_label(u)}: 0 rows found" + other_note)
        return {"found": 0, "updated": 0, "other_vendors": others}
    changed = matched = mismatched = 0
    for part in _chunks(list(data)):
        for n in db.execute(select(TafeNotification).where(TafeNotification.notification_no.in_(part))).scalars():
            info = data[n.notification_no]
            row_date = parse_date(info.get("_date"))
            if ((info.get("_plant") and n.plant and info["_plant"] != n.plant)
                    or (row_date and n.notification_date and row_date != n.notification_date)):
                mismatched += 1          # same number but another plant or date: never attached
                log.warning("response time for %s not attached: page says plant %s, date %s; stored %s, %s",
                            n.notification_no, info.get("_plant"), info.get("_date"), n.plant, n.notification_date)
                continue
            matched += 1
            days = jdump({k: v for k, v in info.items() if k.startswith("days_")})   # TAFE's own text, e.g. "-"
            priority = info.get("priority_type") or n.priority_type
            if (n.priority_type, n.resp_days) != (priority, days):   # unchanged rows are not written again
                n.priority_type, n.resp_days = priority, days
                changed += 1
    db.commit()
    missing = len(data) - matched - mismatched
    note(f"{unit_label(u)}: {len(data)} row(s) found, {matched} matched, {changed} changed"
         + (f", {missing} not in this app" if missing else "") + (f", {mismatched} NOT attached (plant/date differ)" if mismatched else "")
         + other_note)
    return {"found": len(data), "matched": matched, "updated": changed, "not_stored": missing, "mismatched": mismatched,
            "other_vendors": others}


def _scope_rows(db: Session, run: SyncRun) -> list[TafeNotification]:
    """The notifications this run may turn into / update complaints for: those dated inside its own dates, and
    those its own searches listed (by number). A yesterday-only run therefore never changes older records."""
    seen = jload(run.progress, {}).get("seen", [])
    rows = {n.id: n for n in db.execute(select(TafeNotification).where(
        TafeNotification.notification_date.between(run.date_from, run.date_to))).scalars()}
    for part in _chunks(seen):
        rows.update({n.id: n for n in db.execute(
            select(TafeNotification).where(TafeNotification.notification_no.in_(part))).scalars()})
    return sorted(rows.values(), key=lambda n: n.id)


# Why a notification of a run got no new complaint. Checked in this order; each notification gets ONE outcome.
# There is NO age limit: a notification of any date that TAFE returns can become a (draft) complaint. Only a
# genuine problem with the record keeps it from becoming one.
SKIP_REASONS = {
    "no_part_number": "no part number",
    "no_date": "no notification date",
    "deleted": "complaint deleted on purpose before",
    "no_details": "TAFE details not read yet",
    "failed": "could not be saved (error)",
}


def skip_reason(n: TafeNotification) -> str | None:
    """Why this notification (which has no complaint yet) gets no new complaint; None: it gets one.
    Its age is never a reason (the old TAFE_COMPLAINT_DAYS window was removed on 16/12/2026)."""
    if not n.part_number:
        return "no_part_number"
    if not n.notification_date:
        return "no_date"
    if jload(n.detail, {}).get("_dismissed"):
        return "deleted"
    if not jload(n.defect_texts, []) and n.details_error != NO_DEFECT_TEXT:
        return "no_details"    # its TAFE details could not be read (yet): no incomplete complaint until they are
    return None


def skipped_message(skipped: dict) -> str:
    """'2 notifications skipped: 1 no part number, 1 TAFE details not read yet. 1 could not be saved (error).'"""
    reasons = {k: n for k, n in skipped.items() if n and k != "failed"}
    total = sum(reasons.values())
    msg = ""
    if total:
        parts = [f"{n} {SKIP_REASONS[k]}" for k, n in reasons.items()]
        msg = f"{total} notification{'s' if total != 1 else ''} skipped: {', '.join(parts)}."
    if skipped.get("failed"):
        msg = f"{msg} {skipped['failed']} {SKIP_REASONS['failed']}.".strip()
    return msg


OUTCOMES = ("created", "updated", "unchanged")


def merge_outcomes(old: dict, new: dict) -> dict:
    """The run's ONE final outcome per notification, when its complaint step runs more than once (Retry): the latest
    outcome wins, except that a complaint this run created or updated stays "created" / "updated" when a later pass
    finds nothing new."""
    out = dict(old)
    for no, code in new.items():
        before = out.get(no)
        if before == "created" and code in ("updated", "unchanged"):
            continue
        if before == "updated" and code == "unchanged":
            continue
        out[no] = code
    return out


def run_totals(prog: dict) -> dict:
    """Run totals from the per-notification records. By construction they reconcile:
    listed (each notification once) = new + existing; duplicates = the extra rows TAFE showed for notifications
    already listed (within a search, or by another search of the run); and
    considered = created + updated + unchanged + skipped + failed to save."""
    first = prog.get("first_unit", {})
    new_nos = set(prog.get("new_nos", []))
    units, results = prog.get("units", []), prog.get("results", {})
    unique = len(first)
    new = sum(1 for no in first if no in new_nos)
    dups = sum((results.get(str(k), {}).get("duplicates") or 0) + (results.get(str(k), {}).get("repeats") or 0)
               for k, u in enumerate(units) if u.get("kind") == "tips")
    outcomes = prog.get("outcomes", {})
    counts: dict = {}
    for code in outcomes.values():
        counts[code] = counts.get(code, 0) + 1
    reasons = {k: counts[k] for k in SKIP_REASONS if k != "failed" and counts.get(k)}
    return {"listed": unique, "unique_notifications": unique, "new_notifications": new,
            "existing_notifications": unique - new, "duplicates": dups,
            "complaints_considered": len(outcomes), "complaints_created": counts.get("created", 0),
            "complaints_updated": counts.get("updated", 0), "complaints_unchanged": counts.get("unchanged", 0),
            "complaints_skipped": sum(reasons.values()), "skipped_reasons": reasons,
            "complaints_failed": counts.get("failed", 0), "skipped_other": sum(reasons.values())}


def _unit_complaints(db, run, stats, note, deadline=None) -> dict:
    """Turn this run's notifications into draft complaints. EVERY notification in the run's scope gets exactly one
    outcome - created (newly counted in a complaint) / updated / unchanged (already counted, nothing new from TAFE)
    / skipped with a reason / failed - so the counts always add up to the number considered.

    New notifications are grouped per part number (see services/tafe_groups): one multi-defect complaint per part,
    repeats of an issue cumulated, at most TAFE_ISSUES_PER_COMPLAINT defects per complaint. Notifications that
    already have a complaint made one per notification (before the weekly grouping) are updated as before.
    The result has "complete": False when the time ran out; the step then continues in the next call (notifications
    already placed are recognised and not counted twice)."""
    from . import tafe_groups
    expired = tafe_groups.archive_expired(db, note)
    if expired:
        stats["complaints_expired"] = stats.get("complaints_expired", 0) + expired
        db.commit()
    rows = _scope_rows(db, run)
    # load every complaint needed with two queries (not one per notification)
    by_id, by_no = {}, {}
    for part in _chunks([n.complaint_id for n in rows if n.complaint_id]):
        by_id.update({c.id: c for c in db.execute(
            select(Complaint).where(Complaint.id.in_(part)).options(selectinload(Complaint.parts))).scalars()})
    for part in _chunks([n.notification_no for n in rows if not n.complaint_id]):
        by_no.update({c.notification_no: c for c in db.execute(
            select(Complaint).where(Complaint.notification_no.in_(part)).options(selectinload(Complaint.parts))).scalars()})
    made = updated = linked_same = 0
    same: list[int] = []
    outcomes: dict[str, str] = {}   # notification number -> its ONE outcome in this pass
    skipped = {k: 0 for k in SKIP_REASONS}
    refresh: dict[int, list[str]] = {}            # grouped complaint id -> its changed notifications
    waiting: dict[str, list[TafeNotification]] = {}   # part number -> new notifications to place
    for k, n in enumerate(rows):
        c = by_id.get(n.complaint_id) if n.complaint_id else by_no.get(n.notification_no)
        if c is not None and c.group_key:
            if tafe_groups.is_unchanged(c, n):
                same.append(c.id)
                outcomes[n.notification_no] = "unchanged"
            else:
                refresh.setdefault(c.id, []).append(n.notification_no)
            continue
        if c is None:
            reason = skip_reason(n)
            if reason:
                skipped[reason] += 1
                outcomes[n.notification_no] = reason
                continue
            waiting.setdefault(tafe_groups.group_key(n.part_number), []).append(n)
            continue
        # a complaint made for this one notification before the weekly grouping: updated as before
        if unchanged(c, n):
            same.append(c.id)   # nothing new from TAFE: not written again
            outcomes[n.notification_no] = "unchanged"
            continue
        try:
            with db.begin_nested():          # one notification that cannot be saved does not stop the others
                c, created, changed = apply_notification(db, n, c)
        except Exception as e:  # noqa: BLE001 - recorded with its reason, never lost silently
            skipped["failed"] += 1
            outcomes[n.notification_no] = "failed"
            log.exception("complaint for notification %s could not be saved", n.notification_no)
            note(f"complaint for notification {n.notification_no} could not be saved: {type(e).__name__}: {str(e)[:150]}")
            continue
        if created:
            made += 1
            outcomes[n.notification_no] = "created"
        elif changed:
            updated += 1
            outcomes[n.notification_no] = "updated"
        else:
            linked_same += 1      # an existing complaint with nothing new (only linked to its notification)
            outcomes[n.notification_no] = "unchanged"
        if k % 25 == 24:
            db.commit()
    db.commit()
    # grouped complaints whose notifications TAFE changed
    for cid, nos in refresh.items():
        c = by_id[cid]
        try:
            with db.begin_nested():
                changed = tafe_groups.refresh(db, c)
        except Exception as e:  # noqa: BLE001
            for no in nos:
                skipped["failed"] += 1
                outcomes[no] = "failed"
            log.exception("complaint %s could not be updated", c.complaint_code)
            note(f"complaint {c.complaint_code} could not be updated: {type(e).__name__}: {str(e)[:150]}")
            continue
        for no in nos:
            outcomes[no] = "updated" if changed else "unchanged"
        updated += len(nos) if changed else 0
        linked_same += 0 if changed else len(nos)
        db.commit()
    # new notifications: one part number at a time (AI may be asked which reports are the same issue)
    complete = True
    for key, notes in sorted(waiting.items()):
        if deadline is not None and deadline - time.monotonic() < 40:
            complete = False
            break
        snapshot = dict(stats)
        try:
            with db.begin_nested():
                touched, fresh = tafe_groups.place(db, key, notes, stats)
                for c in touched:
                    tafe_groups.refresh(db, c, quiet=c.id in fresh)
        except Exception as e:  # noqa: BLE001 - recorded with its reason, never lost silently
            for n in notes:
                skipped["failed"] += 1
                outcomes[n.notification_no] = "failed"
            stats.clear()
            stats.update(snapshot)          # nothing of this part was saved: its counts are not kept either
            log.exception("notifications of part %s could not be grouped", key)
            note(f"part {key}: notification(s) {', '.join(n.notification_no for n in notes)} "
                 f"could not be saved: {type(e).__name__}: {str(e)[:150]}")
            db.rollback()
            continue
        for n in notes:
            outcomes[n.notification_no] = "created"
        made += len(notes)
        db.commit()
    # TAFE complaints nobody published within TAFE_DRAFT_DAYS: ARCHIVED (never deleted) AFTER this step's new reports
    # were counted (a complaint that got a new report now has just changed, so it gets another full period)
    auto_deleted: list[str] = []   # kept for the run format; automatic deletion no longer exists
    if complete:
        archived = tafe_groups.archive_stale_drafts(db, note)
        if archived:
            stats["drafts_archived"] = stats.get("drafts_archived", 0) + len(archived)
    if same:   # only the "last read from TAFE" time; the complaint's own "updated" time stays as it is
        now = utcnow()
        for part in _chunks(sorted(set(same))):
            db.execute(update(Complaint).where(Complaint.id.in_(part))
                       .values(tafe_synced_at=now, updated_at=Complaint.updated_at)
                       .execution_options(synchronize_session=False))
    db.commit()
    unchanged_n = len(same) + linked_same
    failed_n = skipped["failed"]
    other = sum(skipped.values()) - failed_n
    message = skipped_message(skipped)
    considered = len(outcomes)
    note(f"complaints: {considered} notification(s) considered: {made} created, {updated} updated, "
         f"{unchanged_n} unchanged, {other} skipped, {failed_n} failed to save"
         + (f" ({len(rows) - considered} left for the next call)" if not complete else ""))
    grouped = [f"{stats[k]} {txt}" for k, txt in (("complaints_new", "new complaint(s)"),
                                                   ("issues_added", "new issue(s)"),
                                                   ("repeats_merged", "repeat(s) counted into an existing issue"),
                                                   ("taken_off_tv", "complaint(s) taken off the TV for a new issue"))
               if stats.get(k)]
    if grouped:
        note("grouping so far: " + ", ".join(grouped))
    if message:
        note(message)
    if complete and (made + updated + unchanged_n + other + failed_n != len(rows) or len(outcomes) != len(rows)):
        # never expected; reported in the log and the run, never hidden, and the sync goes on
        log.error("sync %s: complaint outcomes (%s) do not add up to %s notifications", run.run_key,
                  (made, updated, unchanged_n, other, failed_n), len(rows))
        note(f"WARNING: the complaint outcomes do not add up to the {len(rows)} notifications considered")
    # this pass's figures; when the step runs inside a sync, execute() replaces them with the whole run's totals
    stats.update({k: v for k, v in run_totals({"outcomes": outcomes}).items()
                  if k.startswith("complaints_") or k in ("skipped_reasons", "skipped_other")})
    # "history" stays in the result (always 0) so runs saved before 16/12/2026 and new ones have the same shape
    return {"considered": considered, "created": made, "updated": updated, "unchanged": unchanged_n,
            "history": 0, "skipped_other": other, "failed": failed_n,
            "skipped": {k: v for k, v in skipped.items() if v and k != "failed"},
            "message": message, "outcomes": outcomes, "complete": complete, "auto_deleted_nos": auto_deleted}


def _unit_ai(db, run, stats, note, deadline, progress=None) -> bool:
    """True when every complaint of THIS run's notifications that waits for AI was processed (False: out of time,
    continue later). Complaints of other dates are left alone.

    Each complaint is handled on its own: if one is deleted by a person while the sync works on it (or anything
    else goes wrong for it), it is skipped with a note in the log and the other complaints go on."""
    from .translator import ai_status
    if not ai_status()["available"]:
        note("AI steps skipped: AI is not available (check ANTHROPIC_API_KEY / AI_TRANSLATION_ENABLED)")
        return True
    ids = sorted({n.complaint_id for n in _scope_rows(db, run) if n.complaint_id})
    progress = progress or (lambda text: None)

    def current() -> list:
        """This run's complaints as they are NOW (one deleted meanwhile is simply not there any more)."""
        out = []
        for part in _chunks(ids):
            out += db.execute(select(Complaint).where(Complaint.id.in_(part), Complaint.source == TAFE)
                              .options(selectinload(Complaint.parts))).scalars().all()
        return out

    def guarded(cid: int, work):
        """Run one complaint's AI work. Returns (ok, result)."""
        try:
            return True, work()
        except Exception as e:  # noqa: BLE001 - one complaint must never stop the sync
            db.rollback()
            gone = db.get(Complaint, cid) is None
            why = "it was deleted during the sync" if gone else f"{type(e).__name__}: {str(e)[:120]}"
            log.warning("sync %s: AI step skipped complaint %s (%s)", run.run_key, cid, why)
            note(f"AI: complaint {cid} skipped: {why}")
            return False, None

    def translate_pass() -> bool:
        """Hindi and Tamil for this run's complaints whose English is new or changed (mode permitting). A
        complaint whose translations are current costs nothing; a failure is recorded and never stops the run."""
        from .auto_translate import auto_translate, needs_translation
        from .translation_settings import auto_generate
        if not auto_generate(db):
            return True
        rows = current()
        done = 0
        for k, c in enumerate(rows):
            if deadline is not None and deadline - time.monotonic() < 60:
                db.commit()
                return False
            cid = c.id

            def work(c=c):
                if not any(needs_translation(c, p, lg) for p in c.parts for lg in ("hi", "ta")):
                    return None
                progress(f"AI: Hindi and Tamil for {c.complaint_code}")
                for w in auto_translate(db, c, None, None):
                    note(f"{c.complaint_code}: {w}")
                db.commit()
                return True
            ok, did = guarded(cid, work)
            done += bool(ok and did)
        if done:
            stats["translated"] = stats.get("translated", 0) + done
            note(f"AI: Hindi and Tamil written for {done} complaint(s)")
        return True

    if not get_settings().tafe_auto_ai:        # only the translations
        return translate_pass()
    if get_settings().ai_estimate_description:
        from .description_estimate import estimate_for_complaint, needs_estimate
        made = 0
        for c in current():
            if deadline is not None and deadline - time.monotonic() < 90:
                return False
            cid = c.id

            def work(c=c):
                if not needs_estimate(c):
                    return False
                progress(f"AI: probable description for {c.complaint_code}")
                for w in estimate_for_complaint(db, c):
                    note(f"{c.complaint_code}: {w}")
                db.commit()
                return True
            ok, did = guarded(cid, work)
            made += bool(ok and did)
        if made:
            stats["estimated"] = stats.get("estimated", 0) + made
            note(f"AI: {made} probable defect description(s) written from history (TAFE text not available)")
    # Descriptions written by the older one-sentence prompts: rewrite them with the fuller explanation
    from .tafe_complaints import mark_upgrade, needs_upgrade
    for c in current():
        guarded(c.id, lambda c=c: mark_upgrade(c) if needs_upgrade(c) else None)
    db.commit()
    if get_settings().ai_estimate_description:
        from .description_estimate import estimate_for_complaint, needs_upgrade as estimate_upgrade
        redone = 0
        for c in current():
            if deadline is not None and deadline - time.monotonic() < 90:
                db.commit()
                return False
            cid = c.id

            def work(c=c):
                if not estimate_upgrade(c):
                    return False
                for w in estimate_for_complaint(db, c, upgrade=True):
                    note(f"{c.complaint_code}: {w}")
                db.commit()
                return True
            ok, did = guarded(cid, work)
            redone += bool(ok and did)
        if redone:
            note(f"AI: {redone} probable description(s) rewritten with a fuller explanation")
    db.commit()
    tidied = 0
    for c in current():
        if deadline is not None and deadline - time.monotonic() < 60:
            return False
        cid = c.id

        def work(c=c):
            if not needs_ai(c):
                return False
            progress(f"AI: tidying and translating {c.complaint_code}")
            warnings = ai_process(db, c)
            db.commit()
            for w in warnings:
                note(f"{c.complaint_code}: {w}")
            return True
        ok, did = guarded(cid, work)
        if ok and did:
            tidied += 1
            stats["ai_done"] = stats.get("ai_done", 0) + 1
    if tidied:
        note(f"AI: {tidied} complaint(s) tidied and translated")
    if not translate_pass():
        return False
    return True


def run_json(run: SyncRun) -> dict:
    prog = jload(run.progress, {})
    units = prog.get("units", [])
    done, failed, results = set(prog.get("done", [])), prog.get("failed", {}), prog.get("results", {})
    steps = []
    for i, u in enumerate(units):
        state = "failed" if str(i) in failed else "done" if i in done else "waiting"
        steps.append({"label": unit_label(u), "kind": u["kind"], "level": u.get("level"), "plant": u.get("plant"),
                      "state": state, **{k: v for k, v in results.get(str(i), {}).items()}})
    status = run.status
    if status == "running" and run.heartbeat_at <= utcnow() - timedelta(minutes=STALE_MINUTES):
        # it stopped without finishing (server stopped, PC switched off): shown as such, and it can be continued
        # (Continue reads only the searches it had not finished; what it had read is kept)
        status = "interrupted"
    return {
        "id": run.id, "run_key": run.run_key, "trigger": run.trigger, "status": status, "tries": run.tries,
        "date_from": run.date_from.isoformat(), "date_to": run.date_to.isoformat(), "plants": run.plants.split(","),
        "units_total": len(units), "units_done": len(done),
        "current": prog.get("current"), "steps": steps,
        "problems": [{"unit": unit_label(units[int(k)]) if int(k) < len(units) else k, "message": v}
                     for k, v in prog.get("failed", {}).items()],
        "stats": jload(run.stats, {}), "error": run.error,
        # runs from 16/12/2026 keep one outcome per notification: their totals always reconcile (the page shows
        # the full breakdown); older runs only have the figures they stored then
        "detailed": "first_unit" in prog or "outcomes" in prog,
        "log": (run.log or "").splitlines()[-200:],
        "started_at": run.started_at.isoformat(timespec="seconds") + "Z",
        "heartbeat_at": run.heartbeat_at.isoformat(timespec="seconds") + "Z",
        "finished_at": run.finished_at.isoformat(timespec="seconds") + "Z" if run.finished_at else None,
    }


# ---------------------------------------------------------------- preview (dry run)

class PreviewWrite(RuntimeError):
    """Raised if anything tried to write to the database during a preview (never expected)."""


def _unsaved_copy(n: TafeNotification | None, number: str) -> TafeNotification:
    """A copy of a stored notification that is NOT part of any database session (a preview changes it freely)."""
    t = TafeNotification(notification_no=number)
    if n is not None:
        for attr in sa_inspect(TafeNotification).column_attrs:
            setattr(t, attr.key, getattr(n, attr.key))
    return t


def _preview_outcome(db: Session, t: TafeNotification) -> dict:
    """What the complaint step of a real sync would do with this notification (read-only)."""
    c = db.get(Complaint, t.complaint_id) if t.complaint_id else None
    if c is None:
        c = db.execute(select(Complaint).where(Complaint.notification_no == t.notification_no)).scalar_one_or_none()
    if c is None:
        reason = skip_reason(t)
        if reason:
            return {"outcome": "skipped", "reason": SKIP_REASONS[reason]}
        from .tafe_groups import active_complaints, group_key
        home = active_complaints(db, group_key(t.part_number))
        if home:   # counted into the part number's existing complaint (as a repeat or a new defect)
            return {"outcome": "create", "complaint": home[0].complaint_code, "joins_existing": True}
        return {"outcome": "create"}
    if c.group_key:
        from .tafe_groups import is_unchanged
        if is_unchanged(c, t):
            return {"outcome": "unchanged", "complaint": c.complaint_code}
        stored = db.execute(select(TafeNotification).where(
            TafeNotification.notification_no == t.notification_no)).scalar_one_or_none()
        fields = (("qty", "Rejected quantity"), ("status", "TAFE status"), ("lot_no", "Lot no."), ("plant", "Plant"),
                  ("notification_date", "Notification date"), ("part_desc", "Part name"),
                  ("defect_texts", "Defect description"), ("notification_type", "Notification type"))
        changes = [label for attr, label in fields if stored is None or getattr(stored, attr) != getattr(t, attr)]
        return {"outcome": "update", "complaint": c.complaint_code, "changes": changes or ["TAFE details"]}
    t.complaint_id = c.id
    if unchanged(c, t):
        return {"outcome": "unchanged", "complaint": c.complaint_code}
    prev, lock = jload(c.tafe_values, {}), locked(c)
    changed = [k for k, v in values_from(t).items() if prev.get(k) != v]
    out = {"outcome": "update" if changed or c.tafe_status != t.status else "unchanged", "complaint": c.complaint_code,
           "changes": [LABELS.get(k, k) for k in changed if k not in lock]}
    kept = [LABELS.get(k, k) for k in changed if k in lock]
    if kept:
        out["kept_by_admin"] = kept   # an admin edited these fields: the sync records a conflict, it does not overwrite
    return out


def preview(db: Session, date_from: date, date_to: date, plants: list[str] | None = None,
            budget: float | None = None) -> dict:
    """Sign in to TAFE Channel, run the same TIPS I / II searches as a sync, read the details a sync would read,
    and report what the sync WOULD do: create / update / unchanged / skipped (with the reason) per notification.

    Nothing is written to the database: no notification, complaint, sync run or log is created or changed (a
    database write during the preview raises PreviewWrite and is rolled back). Response times are not read (they
    only refresh the response-day columns of stored notifications). Nothing on TAFE is changed either: like a
    sync, only searches and "View" pages are used."""
    from .tafe.reader import TipsList
    s = get_settings()
    plants = plants or s.tafe_plant_list
    deadline = None if budget is None else time.monotonic() + budget
    log_lines: list[str] = []

    def note(msg):
        log_lines.append(msg)

    def refuse_writes(session, flush_context, instances):
        if session.new or session.dirty or session.deleted:
            raise PreviewWrite("a preview must not change the database")

    login = tafe_login.current(db)
    event.listen(db, "before_flush", refuse_writes)
    client = TafeClient(deadline, note, login)
    lists: dict = {}
    found: dict[str, TafeNotification] = {}
    order: list[str] = []
    listed: set[str] = set()
    signed_in = False
    searches, duplicates = [], 0
    details_read = details_failed = 0
    complete, error = True, None
    items, counts, reasons = [], {"create": 0, "update": 0, "unchanged": 0, "skipped": 0}, {}
    try:
        client.login()
        signed_in = True
        for u in [u for u in plan(date_from, date_to, plants) if u["kind"] == "tips"]:
            label = unit_label(u)
            if deadline is not None and deadline - time.monotonic() < 30:
                complete, error = False, "stopped early: the time limit was reached (use a shorter range)"
                break
            level = u["level"]
            entry = {"search": label, "found": 0}
            search = None
            for attempt in (1, 2):
                try:
                    lst = lists.get(level) or lists.setdefault(level, TipsList(client, level))
                    search = lst.run_search(date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"])
                    break
                except SessionExpired:
                    lists.clear()
                    if attempt == 2:
                        raise
                    note("TAFE session expired, signing in again")
                    client.login()
                except TafeError as e:
                    lists.pop(level, None)
                    if attempt == 2:
                        entry["error"] = str(e)[:300]
                        note(f"{label}: FAILED - {e}")
            if search is None:
                searches.append(entry)
                continue
            entry["found"], entry["duplicates"] = len(search.rows), search.duplicates
            duplicates += search.duplicates
            stored = {}
            nos = [r.notification_no for r in search.rows]
            for part in _chunks(nos):
                stored.update({n.notification_no: n for n in db.execute(
                    select(TafeNotification).where(TafeNotification.notification_no.in_(part))).scalars()})
            pending = []
            for row in search.rows:
                no = row.notification_no
                listed.add(no)
                if no in found:           # already listed by another search of this preview
                    entry["repeats"] = entry.get("repeats", 0) + 1
                    continue
                n = stored.get(no)
                t = _unsaved_copy(n, no)
                old_status = t.status
                _apply_row(t, level, row.cells)
                found[no] = t
                order.append(no)
                if _needs_details(t, n is None, old_status):
                    pending.append((row, t))
            for row, t in pending:
                if deadline is not None and deadline - time.monotonic() < 20:
                    complete, error = False, "stopped early: the time limit was reached (use a shorter range)"
                    break
                try:
                    d = lst.details(row)
                except SessionExpired:
                    raise
                except TafeError as e:
                    t.details_error = str(e)[:300]
                    details_failed += 1
                    continue
                defects = [x for x in (d.get("defects") or []) if x]
                if not defects:
                    t.details_error, t.defect_texts = NO_DEFECT_TEXT, None
                    details_failed += 1
                    continue
                t.defect_texts, t.details_error = jdump(defects), None
                if t.qty is None:
                    t.qty = parse_int(d.get("received_qty") or d.get("lot_size"))
                details_read += 1
            entry["details_needed"] = len(pending)
            searches.append(entry)
            note(f"{label}: {entry['found']} notification(s) found, {len(pending)} need details")
            if not complete:
                break
        # stored notifications of these dates that TAFE did not list now are still part of a sync's complaint step
        for n in db.execute(select(TafeNotification).where(
                TafeNotification.notification_date.between(date_from, date_to))).scalars():
            if n.notification_no not in found and (not n.plant or n.plant in plants):
                found[n.notification_no] = _unsaved_copy(n, n.notification_no)
                order.append(n.notification_no)
        for no in order:
            t = found[no]
            o = _preview_outcome(db, t)
            counts[o["outcome"]] += 1
            if o["outcome"] == "skipped":
                reasons[o["reason"]] = reasons.get(o["reason"], 0) + 1
            items.append({"notification_no": no, "tips_level": t.tips_level, "plant": t.plant,
                          "date": t.notification_date.isoformat() if t.notification_date else None,
                          "part_number": t.part_number, "listed_now": no in listed, **o})
        if db.new or db.dirty or db.deleted:   # sessions here do not flush by themselves: refuse pending changes too
            raise PreviewWrite("a preview must not change the database")
    except TafeLoginError as e:
        complete, error = False, str(e)
    except OutOfTime:
        complete, error = False, "stopped early: the time limit was reached (use a shorter range)"
    except TafeError as e:          # e.g. the session expired twice: no partial answer is presented as complete
        complete, error = False, f"TAFE problem: {e}"
        items, counts, reasons = [], {"create": 0, "update": 0, "unchanged": 0, "skipped": 0}, {}
    finally:
        event.remove(db, "before_flush", refuse_writes)
        db.rollback()          # nothing was written; this only ends the read transaction
        client.close()
    failed_searches = [x for x in searches if x.get("error")]
    if failed_searches and complete:
        error = f"{len(failed_searches)} of {len(searches)} TAFE searches failed; their notifications are not in this preview."
    return {"preview": True, "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "plants": plants,
            "complete": complete and not failed_searches, "error": error,
            "login_failed": not signed_in,
            "counts": counts, "skipped_reasons": reasons, "notifications_total": len(items),
            "notifications": items[:PREVIEW_ITEMS], "searches": searches, "duplicates": duplicates,
            "details_read": details_read, "details_failed": details_failed, "requests": client.requests,
            "log": log_lines, "saved": "nothing (preview only)"}
