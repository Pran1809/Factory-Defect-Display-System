"""The TAFE Channel sign-in an administrator can CHANGE in the app, but nobody can read back.

Where things are kept:
  * the user name and password: encrypted together (Fernet: AES-128-CBC + HMAC-SHA256) in the database, table
    app_settings, row "tafe_login";
  * the encryption key: only on the server, TAFE_CRED_KEY (Vercel -> Environment Variables). It is never in the
    database, so a copy of the database alone does not reveal the login.

They are decrypted in memory only, right before the sync signs in to TAFE. No API answer, log line or error message
contains them. Until a login is saved in the app, TAFE_USER / TAFE_PASS from the server settings are used as before.
Once one is saved it always wins: if it cannot be decrypted the sync stops with a clear message, it never quietly
falls back to an older login.
"""
import base64
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from ..config import ConfigurationError, get_settings
from ..db import utcnow
from ..models import Administrator, AppSetting
from .tafe.client import TafeClient, TafeLoginError, TafeRejected

log = logging.getLogger("tafe")

LOGIN_KEY = "tafe_login"                # the encrypted login
REJECTED_KEY = "tafe_login_rejected"    # which login TAFE refused last (a keyed fingerprint, not the login)
TRIES_KEY = "tafe_login_tries"          # when new logins typed on the Sync page were refused
MAX_REJECTED, REJECTED_WINDOW = 3, timedelta(minutes=30)   # wrong tries could lock the TAFE account
CHECK_SECONDS = 60


@dataclass(frozen=True)
class Login:
    user: str = field(repr=False)       # repr=False: never printed in a log or an error report
    password: str = field(repr=False)


class LoginUnreadable(TafeLoginError):
    """A login is saved, but not with the key this server has."""


def _fernet() -> Fernet:
    key = hashlib.sha256(b"rejection-hub tafe login v1:" + get_settings().resolved_tafe_cred_key().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _fingerprint(login: Login) -> str:
    """Tells whether two logins are the same without storing either (keyed with SECRET_KEY)."""
    text = json.dumps([login.user, login.password]).encode()
    return hmac.new(get_settings().resolved_secret_key().encode(), text, hashlib.sha256).hexdigest()


def _put(db: Session, key: str, value: str | None, admin_id: int | None = None) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value, updated_by_id=admin_id))
    else:
        row.value, row.updated_by_id, row.updated_at = value, admin_id, utcnow()


def _value(db: Session, key: str) -> str | None:
    row = db.get(AppSetting, key)
    return row.value if row else None


# ---------------------------------------------------------------- reading (server only)

def current(db: Session) -> Login | None:
    """The login the sync signs in with; None when none is set. Raises LoginUnreadable. Never send this anywhere
    but to TAFE's own sign-in form."""
    token = _value(db, LOGIN_KEY)
    if token:
        try:
            data = json.loads(_fernet().decrypt(token.encode()))
            return Login(data["user"], data["password"])
        except (InvalidToken, ConfigurationError, ValueError, KeyError):
            raise LoginUnreadable("The saved TAFE login cannot be opened with this server's TAFE_CRED_KEY (the key is "
                                  "missing or was changed). Enter the TAFE login again on the TAFE sync page.") from None
    s = get_settings()
    return Login(s.tafe_user.strip(), s.tafe_pass) if s.tafe_configured else None


def configured(db: Session) -> bool:
    return bool(_value(db, LOGIN_KEY)) or get_settings().tafe_configured


def paused(db: Session) -> bool:
    """True when TAFE refused exactly the login in use: Auto Sync then waits for a new login instead of trying the
    same wrong password again and again."""
    refused = _value(db, REJECTED_KEY)
    if not refused:
        return False
    try:
        login = current(db)
    except LoginUnreadable:
        return False
    return login is not None and hmac.compare_digest(refused, _fingerprint(login))


def describe(db: Session) -> dict:
    """What the Sync page may know. Never the user name or the password, not even shortened."""
    row = db.get(AppSetting, LOGIN_KEY)
    saved = bool(row and row.value)
    problem = None
    try:
        current(db)
    except LoginUnreadable as e:
        problem = str(e)
    can_change, why = True, None
    try:
        get_settings().resolved_tafe_cred_key()
    except ConfigurationError as e:
        can_change, why = False, str(e)
    who = db.get(Administrator, row.updated_by_id) if saved and row.updated_by_id else None
    return {"set": configured(db), "source": "app" if saved else ("server" if configured(db) else None),
            "changed_at": row.updated_at.isoformat() + "Z" if saved and row.updated_at else None,
            "changed_by": who.username if who else None,
            "paused": paused(db), "problem": problem, "can_change": can_change, "cannot_change_reason": why}


# ---------------------------------------------------------------- what the sync reports

def note_rejected(db: Session, login: Login) -> None:
    """TAFE refused this login (the caller commits)."""
    _put(db, REJECTED_KEY, _fingerprint(login))


def note_accepted(db: Session) -> None:
    """TAFE accepted the login in use (the caller commits)."""
    if _value(db, REJECTED_KEY):
        _put(db, REJECTED_KEY, None)


# ---------------------------------------------------------------- changing

def _recent_rejections(db: Session) -> list[str]:
    try:
        times = json.loads(_value(db, TRIES_KEY) or "[]")
        return [t for t in times if datetime.fromisoformat(t) > utcnow() - REJECTED_WINDOW]
    except (ValueError, TypeError):
        return []


def too_many_tries(db: Session) -> bool:
    return len(_recent_rejections(db)) >= MAX_REJECTED


def note_failed_try(db: Session) -> int:
    """Remember a refused new login (in the database: Vercel runs several servers). Returns the tries left."""
    times = _recent_rejections(db) + [utcnow().isoformat()]
    _put(db, TRIES_KEY, json.dumps(times))
    db.commit()
    return max(0, MAX_REJECTED - len(times))


def check_with_tafe(login: Login) -> None:
    """Sign in to TAFE once with this login and open the start page. Changes nothing on TAFE or in the database.
    Raises TafeRejected when TAFE refuses it, another TafeError (or OutOfTime) when TAFE gave no clear answer."""
    client = TafeClient(time.monotonic() + CHECK_SECONDS, login=login)
    client.tries = 1        # exactly one attempt: repeating a wrong password could lock the account
    try:
        client.login()
        client.get("/")     # still signed in? (raises SessionExpired if TAFE shows its sign-in form again)
    finally:
        client.close()


def save(db: Session, login: Login, admin_id: int) -> None:
    """Encrypt and store the login (the caller commits)."""
    text = json.dumps({"user": login.user, "password": login.password}).encode()
    _put(db, LOGIN_KEY, _fernet().encrypt(text).decode(), admin_id)
    _put(db, REJECTED_KEY, None)
    _put(db, TRIES_KEY, None)


__all__ = ["Login", "LoginUnreadable", "TafeRejected", "check_with_tafe", "configured", "current", "describe",
           "note_accepted", "note_failed_try", "note_rejected", "paused", "save", "too_many_tries"]
