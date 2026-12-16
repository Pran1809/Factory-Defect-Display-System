"""The translation mode an administrator chooses in the app (stored in app_settings, default B).

A  auto_manual   AI writes Hindi and Tamil automatically; a person approves them.
B  auto_approve  AI writes them automatically and approves the ones that pass every check (default).
C  manual        Nothing is written automatically; a person types (or asks for) each translation.

Server switches still win: AUTO_TRANSLATE=false stops automatic writing, AUTO_APPROVE_TRANSLATIONS=false stops
automatic approval, whatever the mode. Neither ever approves anything that failed a check.
"""
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import AppSetting

KEY = "translation_mode"
AUTO_MANUAL, AUTO_APPROVE, MANUAL = "auto_manual", "auto_approve", "manual"
MODES = {
    AUTO_MANUAL: "Automatic generation, manual approval",
    AUTO_APPROVE: "Automatic generation and automatic approval",
    MANUAL: "Manual translation only",
}
DEFAULT = AUTO_APPROVE   # no manual approval step; anything failing a check waits as Needs Review


def get_mode(db: Session) -> str:
    row = db.get(AppSetting, KEY)
    return row.value if row and row.value in MODES else DEFAULT


def set_mode(db: Session, mode: str, admin_id: int | None) -> None:
    row = db.get(AppSetting, KEY)
    if row is None:
        db.add(AppSetting(key=KEY, value=mode, updated_by_id=admin_id))
    else:
        row.value, row.updated_by_id, row.updated_at = mode, admin_id, utcnow()


def auto_generate(db: Session) -> bool:
    return get_settings().auto_translate and get_mode(db) != MANUAL


def auto_approve(db: Session) -> bool:
    return get_settings().auto_approve_translations and get_mode(db) == AUTO_APPROVE


def describe(db: Session) -> dict:
    s = get_settings()
    mode = get_mode(db)
    row = db.get(AppSetting, KEY)
    return {"mode": mode, "label": MODES[mode], "modes": [{"value": k, "label": v} for k, v in MODES.items()],
            "auto_generate": auto_generate(db), "auto_approve": auto_approve(db),
            "server_auto_translate": s.auto_translate, "server_auto_approve": s.auto_approve_translations,
            "updated_at": row.updated_at.isoformat() + "Z" if row and row.updated_at else None}
