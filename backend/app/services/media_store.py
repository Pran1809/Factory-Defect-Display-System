"""Where photo and video FILES live: the local upload folder or a private Supabase Storage bucket.

MySQL stays the application database. Each media row keeps its object path (stored_filename, for example
"complaint_12/3f9c...e1.jpg") and which store holds the file (storage_backend: "local" or "supabase"), so rows of
both kinds can exist side by side while old files are being migrated.

Supabase credentials are used only here, on the server. The browser only ever receives short-lived signed links
(to view one file, or to upload one new file to one exact path).
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import httpx

from ..config import ConfigurationError, get_settings

log = logging.getLogger("media_store")
LOCAL, SUPABASE = "local", "supabase"


class StorageError(Exception):
    """Storage could not be reached or refused the operation. The message is safe to show (no secrets)."""


class LocalStore:
    name = LOCAL

    def path(self, key: str) -> Path:
        base = get_settings().upload_path.resolve()
        p = (base / key).resolve()
        if base not in p.parents:
            raise StorageError("Invalid file path.")
        return p

    def remove(self, keys: list[str]) -> None:
        for key in keys:
            try:
                self.path(key).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001 - removing is best effort; the database row is already gone
                log.warning("could not remove local file %s", key)


class SupabaseStore:
    """A private bucket. All calls go through the official Supabase Python client (storage3)."""
    name = SUPABASE

    def __init__(self):
        self._client = None
        self._lock = threading.Lock()
        self._signed: dict[str, tuple[str, float]] = {}

    # ---- client ----
    def bucket(self):
        s = get_settings()
        if not (s.supabase_url and s.supabase_secret_key):
            raise StorageError("Supabase Storage is not configured on the server (SUPABASE_URL / SUPABASE_SECRET_KEY).")
        with self._lock:
            if self._client is None:
                try:
                    url = s.supabase_project_url()
                except ConfigurationError as e:  # the message names the setting, never its value
                    raise StorageError(str(e)) from e
                from supabase import ClientOptions, create_client
                self._client = create_client(url, s.supabase_secret_key,
                                             options=ClientOptions(storage_client_timeout=int(s.supabase_timeout_seconds),
                                                                   auto_refresh_token=False, persist_session=False))
        return self._client.storage.from_(s.supabase_bucket)

    @staticmethod
    def _fail(action: str, key: str, exc: Exception):
        # Never include the exception text in user-facing messages: it can contain URLs with tokens.
        log.error("supabase %s failed for %s: %s", action, key, type(exc).__name__)
        raise StorageError(f"File storage is not reachable right now ({action}). Please try again.") from exc

    # ---- operations ----
    def put(self, key: str, src: Path, content_type: str) -> None:
        """Upload a new object (never overwrites an existing one)."""
        try:
            with open(src, "rb") as f:
                self.bucket().upload(key, f, file_options={"content-type": content_type, "upsert": "false",
                                                           "cache-control": "31536000"})
        except StorageError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail("upload", key, e)

    def size(self, key: str) -> int | None:
        """The stored object's size in bytes, or None when it does not exist (-1: exists, size not reported)."""
        try:
            b = self.bucket()
            if not b.exists(key):
                return None
            info = b.info(key) or {}
        except StorageError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail("check", key, e)
        meta = info.get("metadata") or {}
        for v in (info.get("size"), meta.get("size"), meta.get("contentLength")):
            if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
                return int(v)
        return -1

    def signed_url(self, key: str, fresh: bool = False) -> str:
        """A link to read one object. Reused while more than half of its life is left (keeps browser caches warm).
        fresh: always ask for a new link (a player that failed with the cached one asks again)."""
        ttl = max(60, get_settings().supabase_signed_url_seconds)
        now = time.time()
        hit = self._signed.get(key)
        # fresh is honoured at most once a minute per file, so asking again cannot flood the storage service
        if hit and (hit[1] - now > ttl / 2 if not fresh else now - (hit[1] - ttl) < 60):
            return hit[0]
        try:
            res = self.bucket().create_signed_url(key, ttl)
        except StorageError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail("link", key, e)
        url = res.get("signedURL") or res.get("signedUrl")
        if not url:
            raise StorageError("File storage did not return a link.")
        if len(self._signed) > 5000:
            self._signed.clear()
        self._signed[key] = (url, now + ttl)
        return url

    def remaining(self, key: str) -> int:
        """Seconds left on the cached signed link (used for the redirect's cache time)."""
        hit = self._signed.get(key)
        return int(hit[1] - time.time()) if hit else 0

    def upload_url(self, key: str) -> dict:
        """A one-time link that lets the browser upload ONE new object to exactly this path."""
        try:
            res = self.bucket().create_signed_upload_url(key)
        except StorageError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail("upload link", key, e)
        return {"url": res.get("signed_url") or res.get("signedUrl"), "token": res.get("token")}

    def fetch_to(self, key: str, dest: Path, limit: int) -> int:
        """Stream an object into a local file (to check its content). Stops after `limit` bytes."""
        url = self.signed_url(key)
        total = 0
        try:
            with httpx.stream("GET", url, timeout=get_settings().supabase_timeout_seconds, follow_redirects=True) as r:
                if r.status_code in (400, 404):
                    raise FileNotFoundError(key)
                r.raise_for_status()
                with open(dest, "wb") as out:
                    for chunk in r.iter_bytes(1024 * 1024):
                        total += len(chunk)
                        if total > limit:
                            return total
                        out.write(chunk)
        except FileNotFoundError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail("download", key, e)
        return total

    def remove(self, keys: list[str]) -> None:
        if not keys:
            return
        for k in keys:
            self._signed.pop(k, None)
        try:
            self.bucket().remove(list(keys))
        except Exception:  # noqa: BLE001 - best effort; the database row is already gone
            log.warning("could not remove %d object(s) from Supabase", len(keys))


_stores: dict[str, object] = {}


def get_store(name: str | None = None):
    """The store for a row (by its storage_backend), or the one new uploads go to (no name)."""
    name = name or get_settings().storage_mode
    if name not in _stores:
        _stores[name] = SupabaseStore() if name == SUPABASE else LocalStore()
    return _stores[name]


def set_store(name: str, store) -> None:
    """Tests replace the Supabase store with an in-memory stand-in."""
    _stores[name] = store
