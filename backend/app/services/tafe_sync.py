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

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..db import utcnow
from ..models import PUBLISHED, TAFE, Complaint, SyncRun, TafeNotification
from .tafe.client import OutOfTime, TafeClient, TafeLoginError
from .tafe.jsf import SessionExpired, TafeError, clean_lot, norm_notification, parse_date, parse_int
from .tafe_complaints import ai_process, apply_notification, jdump, jload, needs_ai, unchanged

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
PLANT_NAMES = {"1000": "Madurai K Patti", "1030": "Doddaballapur"}


class SyncBusy(Exception):
    pass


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
    now = now.replace(tzinfo=IST) if now.tzinfo is None else now.astimezone(IST)
    slot = current_slot(now, s.tafe_sync_times)
    if slot is None:
        return None
    key = f"schedule-{slot.strftime('%Y%m%d-%H%M')}"
    run = db.execute(select(SyncRun).where(SyncRun.run_key == key)).scalar_one_or_none()
    if run is None:
        if busy_run(db):
            return None
        day = yesterday_ist(now)   # Auto Sync reads ONLY yesterday (India time)
        try:
            run = create_run(db, key, "schedule", day, day, s.tafe_plant_list)
            _log(run, f"Auto Sync: yesterday only, {day.strftime('%d/%m/%Y')} (India time)")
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
                    client = TafeClient(deadline, note)
                if not client.logged_in:
                    client.login()
                expired = errors = 0
                while True:
                    try:
                        if u["kind"] == "tips":
                            results[str(i)] = _unit_tips(db, client, lists, u, stats, note, progress, seen)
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
                results[str(i)] = _unit_complaints(db, run, stats, note)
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


def _unit_tips(db, client, lists, u, stats, note, progress, seen: set) -> dict:
    from .tafe.reader import TipsList
    level, label = u["level"], unit_label(u)
    lst = lists.get(level)
    if lst is None:
        lst = lists[level] = TipsList(client, level)
    search = lst.run_search(date.fromisoformat(u["from"]), date.fromisoformat(u["to"]), u["plant"])
    retried_before = lst.detail_retries
    nos = [r.notification_no for r in search.rows]
    seen.update(nos)
    stored = {}
    for part in _chunks(nos):   # one query for the whole page of results instead of one per row
        stored.update({n.notification_no: n for n in db.execute(
            select(TafeNotification).where(TafeNotification.notification_no.in_(part))).scalars()})
    pending, new = [], 0
    for row in search.rows:
        n, needs = _store_row(db, level, row, stats, stored.get(row.notification_no))
        new += row.notification_no not in stored
        stored[row.notification_no] = n
        if needs:
            pending.append((row, n))
    db.commit()
    extra = f" (TAFE listed {search.duplicates} of them more than once; each is stored once)" if search.duplicates else ""
    note(f"{label}: {len(search.rows)} notification(s) found{extra}, {new} new, {len(pending)} need details")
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
    return {"found": len(search.rows), "new": new, "details_needed": len(pending), "details_read": read,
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
SKIP_REASONS = {
    "no_part_number": "no part number",
    "no_date": "no notification date",
    "older_than_window": "older than the {days}-day complaint window",
    "deleted": "complaint deleted on purpose before",
    "no_details": "TAFE details not read yet",
    "failed": "could not be saved (error)",
}
HISTORY = "older_than_window"   # kept as historical notifications (analytics, AI), on purpose


def skip_reason(n: TafeNotification, oldest: date) -> str | None:
    """Why this notification (which has no complaint yet) gets no new complaint; None: it gets one."""
    if not n.part_number:
        return "no_part_number"
    if not n.notification_date:
        return "no_date"
    if n.notification_date < oldest:
        return "older_than_window"
    if jload(n.detail, {}).get("_dismissed"):
        return "deleted"
    if not jload(n.defect_texts, []) and n.details_error != NO_DEFECT_TEXT:
        return "no_details"    # its TAFE details could not be read (yet): no incomplete complaint until they are
    return None


def skipped_message(skipped: dict, days: int) -> str:
    """'7 notifications skipped: 7 older than the 45-day complaint window. Retained as historical notifications.'"""
    total = sum(skipped.values())
    if not total:
        return ""
    parts = [f"{n} {SKIP_REASONS[k].format(days=days)}" for k, n in skipped.items() if n]
    msg = f"{total} notification{'s' if total != 1 else ''} skipped: {', '.join(parts)}."
    if skipped.get(HISTORY):
        msg += (" Retained as historical notifications." if skipped[HISTORY] == total else
                f" The {skipped[HISTORY]} older one(s) are retained as historical notifications.")
    return msg


def _unit_complaints(db, run, stats, note) -> dict:
    """Turn this run's notifications into draft complaints. EVERY notification in the run's scope gets exactly one
    outcome - created / updated / unchanged (it already has an up-to-date complaint) / skipped with a reason -
    so the counts always add up to the number considered."""
    rows = _scope_rows(db, run)
    days = get_settings().tafe_complaint_days
    oldest = date.today() - timedelta(days=days)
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
    skipped = {k: 0 for k in SKIP_REASONS}
    touched_published = False
    for k, n in enumerate(rows):
        c = by_id.get(n.complaint_id) if n.complaint_id else by_no.get(n.notification_no)
        if c is None:
            reason = skip_reason(n, oldest)
            if reason:
                skipped[reason] += 1
                continue
        if c is not None and unchanged(c, n):
            same.append(c.id)   # nothing new from TAFE: not written again
            continue
        try:
            with db.begin_nested():          # one notification that cannot be saved does not stop the others
                c, created, changed = apply_notification(db, n, c)
        except Exception as e:  # noqa: BLE001 - recorded as a skip with its reason, never lost silently
            skipped["failed"] += 1
            log.exception("complaint for notification %s could not be saved", n.notification_no)
            note(f"complaint for notification {n.notification_no} could not be saved: {type(e).__name__}: {str(e)[:150]}")
            continue
        if created:
            made += 1
        elif changed:
            updated += 1
            touched_published |= c.status_code == PUBLISHED
        else:
            linked_same += 1      # an existing complaint with nothing new (only linked to its notification)
        if k % 25 == 24:
            db.commit()
    if same:   # only the "last read from TAFE" time; the complaint's own "updated" time stays as it is
        now = utcnow()
        for part in _chunks(same):
            db.execute(update(Complaint).where(Complaint.id.in_(part))
                       .values(tafe_synced_at=now, updated_at=Complaint.updated_at)
                       .execution_options(synchronize_session=False))
    db.commit()
    unchanged_n = len(same) + linked_same
    history = skipped[HISTORY]
    other = sum(skipped.values()) - history
    stats["complaints_created"] = stats.get("complaints_created", 0) + made
    stats["complaints_updated"] = stats.get("complaints_updated", 0) + updated
    stats["complaints_unchanged"] = stats.get("complaints_unchanged", 0) + unchanged_n
    stats["history_only"] = stats.get("history_only", 0) + history
    stats["skipped_other"] = stats.get("skipped_other", 0) + other
    stats["complaint_days"] = days
    message = skipped_message(skipped, days)
    note(f"complaints: {len(rows)} notification(s) considered: {made} created, {updated} updated, "
         f"{unchanged_n} unchanged, {history} retained as history, {other} skipped for other reasons")
    if message:
        note(message)
    if made + updated + unchanged_n + history + other != len(rows):   # never expected; reported, never hidden
        log.error("sync %s: complaint outcomes (%s) do not add up to %s notifications", run.run_key,
                  (made, updated, unchanged_n, history, other), len(rows))
    return {"considered": len(rows), "created": made, "updated": updated, "unchanged": unchanged_n,
            "history": history, "skipped_other": other, "skipped": {k: v for k, v in skipped.items() if v},
            "window_days": days, "message": message}


def _unit_ai(db, run, stats, note, deadline, progress=None) -> bool:
    """True when every complaint of THIS run's notifications that waits for AI was processed (False: out of time,
    continue later). Complaints of other dates are left alone."""
    from .translator import ai_status
    if not ai_status()["available"]:
        note("AI steps skipped: AI is not available (check ANTHROPIC_API_KEY / AI_TRANSLATION_ENABLED)")
        return True
    ids = [n.complaint_id for n in _scope_rows(db, run) if n.complaint_id]
    rows = []
    for part in _chunks(ids):
        rows += db.execute(select(Complaint).where(Complaint.id.in_(part), Complaint.source == TAFE)
                           .options(selectinload(Complaint.parts))).scalars().all()
    progress = progress or (lambda text: None)

    def translate_pass() -> bool:
        """Hindi and Tamil for this run's complaints whose English is new or changed (mode permitting). A
        complaint whose translations are current costs nothing; a failure is recorded and never stops the run."""
        from .auto_translate import auto_translate, needs_translation
        from .translation_settings import auto_generate
        if not auto_generate(db):
            return True
        todo = [c for c in rows if any(needs_translation(c, p, lg) for p in c.parts for lg in ("hi", "ta"))]
        for k, c in enumerate(todo):
            if deadline is not None and deadline - time.monotonic() < 60:
                db.commit()
                return False
            progress(f"AI: Hindi and Tamil {k + 1} of {len(todo)}")
            for w in auto_translate(db, c, None, None):
                note(f"{c.complaint_code}: {w}")
            db.commit()
        if todo:
            stats["translated"] = stats.get("translated", 0) + len(todo)
            note(f"AI: Hindi and Tamil written for {len(todo)} complaint(s)")
        return True

    if not get_settings().tafe_auto_ai:        # only the translations
        return translate_pass()
    if get_settings().ai_estimate_description:
        from .description_estimate import estimate_for_complaint, needs_estimate
        made = 0
        for c in rows:
            if not needs_estimate(c):
                continue
            if deadline is not None and deadline - time.monotonic() < 90:
                return False
            progress(f"AI: probable description for {c.complaint_code}")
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
    for k, c in enumerate(waiting):
        if deadline is not None and deadline - time.monotonic() < 60:
            return False
        progress(f"AI: tidying and translating {k + 1} of {len(waiting)}")
        warnings = ai_process(db, c)
        db.commit()
        stats["ai_done"] = stats.get("ai_done", 0) + 1
        for w in warnings:
            note(f"{c.complaint_code}: {w}")
    if waiting:
        note(f"AI: {len(waiting)} complaint(s) tidied and translated")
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
        "log": (run.log or "").splitlines()[-200:],
        "started_at": run.started_at.isoformat(timespec="seconds") + "Z",
        "heartbeat_at": run.heartbeat_at.isoformat(timespec="seconds") + "Z",
        "finished_at": run.finished_at.isoformat(timespec="seconds") + "Z" if run.finished_at else None,
    }
