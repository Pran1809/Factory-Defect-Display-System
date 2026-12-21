import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db, utcnow
from ..models import Administrator
from ..schemas import ChangePasswordIn, LoginIn
from ..security import (
    _csrf_check, clear_session_cookie, create_session_token, find_admin, get_current_admin, hash_password,
    login_throttle, set_session_cookie, verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
log = logging.getLogger("auth")
_dummy: list[str] = []


def _dummy_hash() -> str:
    """A real hash to check against when the user does not exist (same time either way). Made on first use: making
    it costs about 0.3 s, which every new Vercel instance used to pay before answering anything."""
    if not _dummy:
        _dummy.append(hash_password("timing-equaliser"))
    return _dummy[0]


def me_json(a: Administrator) -> dict:
    return {"username": a.username, "must_change_password": a.must_change_password}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    _csrf_check(request)
    key = request.client.host if request.client else "unknown"
    if login_throttle.blocked(key):
        raise HTTPException(429, detail={"code": "too_many_attempts",
                                         "message": "Too many failed sign-in attempts. Try again in 15 minutes."})
    admin = find_admin(db, body.username)
    ok = verify_password(body.password, admin.password_hash if admin else _dummy_hash())
    if not admin or not ok or not admin.is_active:
        login_throttle.fail(key)
        log.warning("failed login for '%s' from %s", body.username[:64], key)
        raise HTTPException(401, detail={"code": "invalid_credentials", "message": "Incorrect username or password."})
    login_throttle.reset(key)
    admin.last_login_at = utcnow()
    db.commit()
    set_session_cookie(response, create_session_token(admin))
    log.info("admin '%s' signed in", admin.username)
    return me_json(admin)


@router.post("/logout")
def logout(response: Response, request: Request, db: Session = Depends(get_db)):
    _csrf_check(request)
    from ..security import admin_from_request
    admin = admin_from_request(request, db)
    if admin:
        admin.token_version += 1  # invalidates the token even if a copy was kept
        db.commit()
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(admin: Administrator = Depends(get_current_admin)):
    return me_json(admin)


@router.post("/change-password")
def change_password(body: ChangePasswordIn, response: Response, admin: Administrator = Depends(get_current_admin),
                    db: Session = Depends(get_db)):
    admin = db.merge(admin)
    if not verify_password(body.current_password, admin.password_hash):
        raise HTTPException(400, detail={"code": "wrong_password", "message": "Current password is incorrect."})
    new = body.new_password
    initial = get_settings().initial_admin_password
    if new == body.current_password or (initial and new == initial):
        raise HTTPException(400, detail={"code": "weak_password", "message": "Choose a new password different from the old one."})
    if new.lower() == admin.username.lower() or new.isdigit() or new.isalpha():
        raise HTTPException(400, detail={"code": "weak_password",
                                         "message": "Use at least 8 characters with both letters and numbers or symbols."})
    admin.password_hash = hash_password(new)
    admin.must_change_password = False
    admin.token_version += 1
    db.commit()
    set_session_cookie(response, create_session_token(admin))
    log.info("admin '%s' changed password", admin.username)
    return me_json(admin)
