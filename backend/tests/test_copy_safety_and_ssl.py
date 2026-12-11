"""The copy tool never prints secrets or row contents, and PostgreSQL SSL really verifies the server certificate.

The certificate tests that need a server run only when TEST_DATABASE_URL is a local PostgreSQL started with SSL and
TEST_PG_SSL_CA names the CA file that signed its certificate (a throwaway CA made for testing, never a real one).
Every certificate authority below is generated on the fly by the test itself.
"""
import datetime as dt
import importlib.util
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.db import make_engine
from app.services import db_copy

from .conftest import TEST_DB

SECRET = "Sekret-Pa55-$2b$12$NOTAREALHASHvalue"
ROOT = Path(__file__).resolve().parents[2]


def _db():
    return make_url(TEST_DB)


# ---------------------------------------------------------------- hidden parameters and safe messages

def test_copy_engine_hides_parameters():
    eng = db_copy.copy_engine(TEST_DB)
    try:
        assert eng.hide_parameters is True
    finally:
        eng.dispose()


def test_database_error_never_shows_row_values():
    eng = db_copy.copy_engine(TEST_DB)
    try:
        with eng.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS secret_probe_test"))
            c.execute(text("CREATE TABLE secret_probe_test (id INTEGER PRIMARY KEY, v VARCHAR(80) UNIQUE)"))
        with pytest.raises(Exception) as info:
            with eng.begin() as c:
                c.execute(text("INSERT INTO secret_probe_test (id, v) VALUES (:i, :v)"), [{"i": 1, "v": SECRET},
                                                                                           {"i": 2, "v": SECRET}])
        raw = str(info.value)
        assert "hide_parameters" in raw  # SQLAlchemy left the parameters out of its own message
        msg = db_copy.safe_error(info.value)
        assert SECRET not in msg and "$2b$" not in msg and "Row values are hidden" in msg
        assert "A row with the same key already exists." in msg or "1062" in msg
    finally:
        with eng.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS secret_probe_test"))
        eng.dispose()


@pytest.mark.parametrize("url", [
    f"postgresql://someone:{SECRET}@127.0.0.1:1/nothing_test",
    f"mysql+pymysql://someone:{SECRET}@127.0.0.1:1/nothing_test",
])
def test_connection_failure_message_hides_address_and_password(url, monkeypatch):
    monkeypatch.setattr(get_settings(), "database_ssl", "disable")
    eng = db_copy.copy_engine(url)
    with pytest.raises(Exception) as info:
        with eng.connect():
            pass
    eng.dispose()
    msg = db_copy.safe_error(info.value)
    assert SECRET not in msg and "127.0.0.1" not in msg and "someone" not in msg
    assert "connect" in msg.lower() or "could not be reached" in msg


def test_unreadable_address_and_unexpected_errors_are_summarised():
    with pytest.raises(Exception) as info:
        db_copy.copy_engine(f"this is not an address {SECRET}")
    assert SECRET not in db_copy.safe_error(info.value)
    msg = db_copy.safe_error(RuntimeError(f"row: complaint text, hash {SECRET}"))
    assert SECRET not in msg and "RuntimeError" in msg and "hidden" in msg
    assert db_copy.safe_error(db_copy.CopyError("Source and target are the same database.")) == \
        "Source and target are the same database."


def _load_cli():
    spec = importlib.util.spec_from_file_location("migrate_cli", ROOT / "scripts" / "migrate_mysql_to_postgres.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_prints_no_secret_when_it_cannot_connect(monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setattr(get_settings(), "database_ssl", "disable")
    monkeypatch.setenv("SOURCE_DATABASE_URL", f"mysql+pymysql://someone:{SECRET}@127.0.0.1:1/source_test")
    monkeypatch.setenv("TARGET_DATABASE_URL", f"postgresql://someone:{SECRET}@127.0.0.1:1/target_test")
    monkeypatch.setattr(sys, "argv", ["migrate_mysql_to_postgres.py"])
    assert cli.main() == 1
    out = capsys.readouterr()
    text_out = out.out + out.err
    assert "STOPPED:" in text_out and SECRET not in text_out and "127.0.0.1" not in text_out
    assert "Traceback" not in text_out


def test_cli_hides_details_of_unexpected_errors(monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setenv("SOURCE_DATABASE_URL", TEST_DB)
    monkeypatch.setenv("TARGET_DATABASE_URL", f"postgresql://someone:{SECRET}@127.0.0.1:1/target_test")
    monkeypatch.setattr(sys, "argv", ["migrate_mysql_to_postgres.py", "--apply", "--create-schema"])

    def boom(*a, **k):
        raise ValueError(f"row {{'username': 'admin', 'password_hash': '{SECRET}', 'description': 'burr'}}")
    monkeypatch.setattr(db_copy, "run", boom)
    assert cli.main() == 1
    out = capsys.readouterr()
    text_out = out.out + out.err
    assert SECRET not in text_out and "password_hash" not in text_out and "burr" not in text_out
    assert "ValueError" in text_out and "Nothing was committed unless" in text_out


# ---------------------------------------------------------------- certificate verification against a real server

def _make_ca(name: str):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


SSL_CA = os.environ.get("TEST_PG_SSL_CA")
needs_tls_server = pytest.mark.skipif(
    not (SSL_CA and _db().get_backend_name() == "postgresql" and (_db().host or "") in ("localhost", "127.0.0.1")),
    reason="needs a local PostgreSQL test server with SSL on and TEST_PG_SSL_CA set")


def _connect(monkeypatch, host, mode, ca):
    monkeypatch.setattr(get_settings(), "database_ssl", mode)
    monkeypatch.setattr(get_settings(), "database_ssl_root_cert", ca)
    eng = make_engine(_db().set(host=host), serverless=True, hide_parameters=True)
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).scalar()
    finally:
        eng.dispose()


@needs_tls_server
def test_verify_accepts_the_right_ca_and_encrypts(monkeypatch):
    assert _connect(monkeypatch, "localhost", "verify", SSL_CA) is True
    # a CA given in auto mode means "verify"
    assert _connect(monkeypatch, "localhost", "auto", SSL_CA) is True


@needs_tls_server
def test_verify_rejects_a_server_signed_by_another_ca(monkeypatch, tmp_path):
    other = tmp_path / "other-ca.crt"
    other.write_bytes(_make_ca("Some other CA"))
    with pytest.raises(Exception) as info:
        _connect(monkeypatch, "localhost", "verify", str(other))
    assert "CERTIFICATE_VERIFY_FAILED" in repr(info.value.__cause__ or info.value) or \
        "certificate verify failed" in str(info.value).lower()
    msg = db_copy.safe_error(info.value)
    assert "certificate could not be verified" in msg and "localhost" not in msg


@needs_tls_server
def test_verify_rejects_a_host_name_the_certificate_does_not_cover(monkeypatch):
    # the test server's certificate names only "localhost"; reaching it as 127.0.0.1 must fail the host name check
    with pytest.raises(Exception) as info:
        _connect(monkeypatch, "127.0.0.1", "verify", SSL_CA)
    assert "mismatch" in str(info.value).lower() or "not valid for" in str(info.value).lower() or \
        "CERTIFICATE_VERIFY_FAILED" in str(info.value)
    msg = db_copy.safe_error(info.value)
    assert "certificate could not be verified" in msg and "127.0.0.1" not in msg


@needs_tls_server
def test_require_encrypts_without_checking(monkeypatch):
    assert _connect(monkeypatch, "127.0.0.1", "require", None) is True
