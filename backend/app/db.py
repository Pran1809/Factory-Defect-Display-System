"""Database engine and session handling."""
import os

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        if os.environ.get("VERCEL"):
            # Serverless: each function instance is short-lived and may be frozen between requests, so a pool of
            # kept-open connections would go stale. Open one per request instead.
            _engine = create_engine(get_settings().database_url, poolclass=NullPool, future=True)
        else:
            _engine = create_engine(
                get_settings().database_url, pool_pre_ping=True, pool_recycle=3600, future=True
            )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def SessionLocal():
    get_engine()
    return _SessionLocal()


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def utcnow():
    """Naive UTC timestamp (stored in DATETIME columns, sent to the browser with a Z suffix)."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(tzinfo=None)
