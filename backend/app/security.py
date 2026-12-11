"""Password hashing, session tokens and admin dependencies."""
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from threading import Lock

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import Administrator

COOKIE_NAME = "dd_session"
ALGORITHM = "HS256"


def find_admin(db: Session, username: str) -> Administrator | None:
    """The administrator with this username, ignoring upper / lower case on every database.
    (MySQL's utf8mb4_unicode_ci collation already compared case-insensitively; PostgreSQL does not.)
    If two accounts ever differ only in case, the exact spelling wins, then the oldest account."""
    name = (username or "").strip()
    if not name:
        return None
    rows = db.execute(select(Administrator).where(func.lower(Administrator.username) == name.lower())
                      .order_by(Administrator.id)).scalars().all()
    return pick_admin(rows, name)


def pick_admin(rows: list, name: str):
    """Among accounts whose names match ignoring case (oldest first): the exact spelling, else the oldest."""
    return next((a for a in rows if a.username == name), rows[0] if rows else None)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode())
    except ValueError:
        return False


def create_session_token(admin: Administrator) -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": str(admin.id), "ver": admin.token_version, "iat": now,
               "exp": now + timedelta(hours=s.session_hours)}
    return jwt.encode(payload, s.resolved_secret_key(), algorithm=ALGORITHM)


def set_session_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(COOKIE_NAME, token, max_age=s.session_hours * 3600, httponly=True,
                        secure=s.cookie_secure, samesite="strict", path="/")


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def admin_from_request(request: Request, db: Session) -> Administrator | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = jwt.decode(token, get_settings().resolved_secret_key(), algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None
    admin = db.get(Administrator, int(data.get("sub", 0)))
    if not admin or not admin.is_active or admin.token_version != data.get("ver"):
        return None
    return admin


def _csrf_check(request: Request) -> None:
    # Browsers cannot send this custom header cross-site without a CORS preflight we do not allow.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(403, detail={"code": "csrf", "message": "Request blocked: missing security header."})


def get_current_admin(request: Request, db: Session = Depends(get_db)) -> Administrator:
    _csrf_check(request)
    admin = admin_from_request(request, db)
    if not admin:
        raise HTTPException(401, detail={"code": "not_authenticated", "message": "Please sign in."})
    return admin


def require_admin(admin: Administrator = Depends(get_current_admin)) -> Administrator:
    """Full admin access: blocked until the default password has been changed."""
    if admin.must_change_password:
        raise HTTPException(403, detail={"code": "password_change_required",
                                         "message": "Change the default password before continuing."})
    return admin


class LoginThrottle:
    """Simple in-memory brute-force protection: max failures per IP in a time window."""

    def __init__(self, max_failures: int = 8, window_seconds: int = 900):
        self.max_failures, self.window = max_failures, window_seconds
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = Lock()

    def _prune(self, key: str) -> deque:
        q, cutoff = self._fails[key], time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key)) >= self.max_failures

    def fail(self, key: str) -> None:
        with self._lock:
            self._prune(key).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


login_throttle = LoginThrottle()
