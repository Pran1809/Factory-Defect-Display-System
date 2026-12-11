"""Database engine and session handling.

Works with MySQL (local development, PyMySQL driver) and PostgreSQL (for example Supabase, pg8000 driver - pure
Python, so it installs everywhere). The engine is chosen by DATABASE_URL:
    mysql+pymysql://USER:PASSWORD@localhost:3306/defect_display?charset=utf8mb4
    postgresql://USER:PASSWORD@HOST:5432/postgres            (postgres:// and postgresql:// get the pg8000 driver)
"""
import os
import ssl

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import NullPool

from .config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None

SSL_MODES = ("auto", "disable", "require", "verify")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# Hosted PostgreSQL whose server certificate is signed by the provider's own CA (not a public one): verifying it needs
# that CA file, so plain "auto" is not allowed to fall back to an unverified connection there.
PRIVATE_CA_HOSTS = ("supabase.co", "supabase.com")


class DatabaseSSLError(RuntimeError):
    """The PostgreSQL SSL settings are missing or unsafe. The message never contains a password."""


def normalize_url(url: str | URL) -> URL:
    """Pick the bundled drivers: pymysql for MySQL, pg8000 for PostgreSQL."""
    u = make_url(str(url)) if not isinstance(url, URL) else url
    if u.drivername in ("postgres", "postgresql"):
        u = u.set(drivername="postgresql+pg8000")
    elif u.drivername == "mysql":
        u = u.set(drivername="mysql+pymysql")
    return u


def is_postgres(url: str | URL) -> bool:
    return normalize_url(url).get_backend_name() == "postgresql"


def _is_private_ca_host(host: str) -> bool:
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in PRIVATE_CA_HOSTS)


def _verify_context(root_cert: str | None, host: str):
    """Encrypted, and the server must prove it is the real server: certificate chain AND host name are checked."""
    if root_cert:
        path = os.path.expanduser(root_cert)
        if not os.path.isabs(path):  # relative paths are read from the backend folder (same on this PC and Vercel)
            from .config import BACKEND_DIR
            path = str(BACKEND_DIR / path)
        if not os.path.isfile(path):
            raise DatabaseSSLError(f"DATABASE_SSL_ROOT_CERT file not found: {path}")
        try:
            ctx = ssl.create_default_context(cafile=path)
        except (ssl.SSLError, OSError, ValueError) as e:
            raise DatabaseSSLError(f"DATABASE_SSL_ROOT_CERT is not a valid CA certificate file ({type(e).__name__}).")
    elif _is_private_ca_host(host):
        raise DatabaseSSLError("DATABASE_SSL=verify for Supabase needs DATABASE_SSL_ROOT_CERT: the path to the CA "
                               "certificate downloaded from your Supabase dashboard (Database settings -> SSL).")
    else:
        ctx = ssl.create_default_context()  # public certificate authorities trusted by this computer
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _pg_ssl(u: URL, mode: str, root_cert: str | None):
    """SSL for PostgreSQL. Returns (url without libpq-only options, ssl context or None).

    auto     localhost: no SSL. CA file given (DATABASE_SSL_ROOT_CERT or sslrootcert= in the URL): verify.
             Supabase without a CA file: refused (set the CA file, or choose require deliberately).
             Other remote hosts: verify if the URL says sslmode=verify-full / verify-ca, otherwise require.
    verify   encrypted; certificate chain and host name checked (Supabase: needs the CA file).
    require  encrypted; certificate NOT checked (protects against eavesdropping, not against impersonation).
    disable  no SSL (local development only).
    """
    query = dict(u.query)
    url_mode = query.pop("sslmode", None)  # libpq-style options in pasted connection strings; pg8000 has its own
    root_cert = root_cert or query.pop("sslrootcert", None)
    query.pop("sslrootcert", None)
    u = u.set(query=query)
    mode = (mode or "auto").lower()
    if mode not in SSL_MODES:
        raise DatabaseSSLError(f"DATABASE_SSL must be one of {', '.join(SSL_MODES)} (not {mode!r}).")
    host = (u.host or "localhost").lower()
    if mode == "auto":
        if url_mode in ("disable", "allow", "prefer") and _is_private_ca_host(host):
            raise DatabaseSSLError("The Supabase address asks for an unencrypted connection (sslmode in the URL). "
                                   "Remove sslmode from the address and use DATABASE_SSL=verify with the CA file.")
        if url_mode in ("disable", "allow"):
            mode = "disable"
        elif root_cert or url_mode in ("verify-ca", "verify-full"):
            mode = "verify"
        elif host in LOCAL_HOSTS:
            mode = "disable"
        elif _is_private_ca_host(host):
            raise DatabaseSSLError(
                "Supabase connections must verify the server certificate. Download the CA certificate from your "
                "Supabase dashboard (Project Settings -> Database -> SSL Configuration), save it, and set "
                "DATABASE_SSL=verify and DATABASE_SSL_ROOT_CERT=<path to that file> in backend/.env. "
                "(DATABASE_SSL=require connects without checking the certificate; not recommended.)")
        else:
            mode = "require"
    if mode == "disable":
        return u, None
    if mode == "verify":
        return u, _verify_context(root_cert, host)
    ctx = ssl.create_default_context()  # "require": encrypted, certificate not checked (like libpq sslmode=require)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return u, ctx


def make_engine(url: str | URL | None = None, serverless: bool | None = None, **kw):
    """An engine for the app or for tools (the MySQL -> PostgreSQL copy uses one for each side)."""
    s = get_settings()
    u = normalize_url(url or s.database_url)
    serverless = bool(os.environ.get("VERCEL")) if serverless is None else serverless
    connect_args = {}
    if u.get_backend_name() == "postgresql":
        u, ctx = _pg_ssl(u, s.database_ssl, s.database_ssl_root_cert)
        if ctx is not None:
            connect_args["ssl_context"] = ctx
        connect_args["timeout"] = 15
    if serverless:
        # Serverless: each function instance is short-lived and may be frozen between requests, so a pool of
        # kept-open connections would go stale. Open one per request instead.
        return create_engine(u, poolclass=NullPool, connect_args=connect_args, **kw)
    return create_engine(u, pool_pre_ping=True, pool_recycle=1800, connect_args=connect_args, **kw)


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine()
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
    """Naive UTC timestamp (stored in DATETIME / TIMESTAMP columns, sent to the browser with a Z suffix)."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(tzinfo=None)
