"""PC only: runs the TAFE sync at TAFE_SYNC_TIMES (India time) while the server is running.
On Vercel this is off; vercel.json's crons call /api/cron/tafe-sync instead."""
import logging
import threading

from ..config import get_settings, on_vercel

log = logging.getLogger("scheduler")
_stop = threading.Event()
_thread: threading.Thread | None = None


def _loop():
    from ..db import SessionLocal
    from . import tafe_login
    from .tafe_sync import scheduled_tick
    while not _stop.wait(60):
        try:
            with SessionLocal() as db:
                if tafe_login.configured(db):   # checked each time: the login can be entered while the server runs
                    scheduled_tick(db, budget=None)
        except Exception:  # noqa: BLE001 - the loop must keep going
            log.exception("scheduled TAFE sync check failed")


def start() -> bool:
    global _thread
    s = get_settings()
    if on_vercel() or not s.tafe_scheduler or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="tafe-scheduler", daemon=True)
    _thread.start()
    log.info("TAFE sync scheduled daily at %s (India time), plants %s", s.tafe_sync_times, s.tafe_plants)
    return True


def stop() -> None:
    _stop.set()
