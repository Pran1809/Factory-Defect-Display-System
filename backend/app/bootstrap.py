"""Startup tasks: apply migrations and create the first administrator."""
import logging

from sqlalchemy import func, select

from .config import BACKEND_DIR, get_settings
from .db import SessionLocal
from .models import Administrator
from .security import hash_password

log = logging.getLogger("bootstrap")


def alembic_config():
    from alembic.config import Config   # loaded only when migrations run (not at every Vercel start)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.attributes["configure_logger"] = False
    return cfg


def run_migrations() -> None:
    """Additive, versioned migrations (alembic). Existing data is never dropped."""
    from alembic import command
    command.upgrade(alembic_config(), "head")
    log.info("database schema is up to date")


def ensure_initial_admin() -> None:
    s = get_settings()
    with SessionLocal() as db:
        if db.execute(select(func.count()).select_from(Administrator)).scalar_one() > 0:
            return
        if not s.initial_admin_password:
            log.warning("No administrator exists and INITIAL_ADMIN_PASSWORD is not set - set it in backend/.env.")
            return
        db.add(Administrator(username=s.initial_admin_username.strip(),
                             password_hash=hash_password(s.initial_admin_password),
                             must_change_password=True))
        db.commit()
        log.info("created initial administrator '%s' (password change required at first sign-in)",
                 s.initial_admin_username)
