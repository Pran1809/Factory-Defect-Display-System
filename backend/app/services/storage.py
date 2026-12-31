"""Photo and video validation and storage.

Files are streamed to a temporary file (never held fully in memory), checked by their CONTENT (not by the
name or the browser-supplied type), and only then moved into the upload folder under a random name.
A failed or invalid upload leaves nothing behind. Original files are kept byte-for-byte.
"""
import hashlib
import os
import re
import shutil
import tempfile
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from PIL import Image

from ..config import get_settings
from . import video_codec
from .media_store import LOCAL, SUPABASE, StorageError, get_store

IMAGE_FORMATS = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "WEBP": ("image/webp", ".webp")}
Image.MAX_IMAGE_PIXELS = 60_000_000  # guards against decompression bombs
CHUNK = 1024 * 1024
ACCEPTED = "JPG, JPEG, PNG, WEBP, MP4 or WEBM"


@dataclass
class ReceivedMedia:
    tmp_path: Path
    media_type: str  # image | video
    mime_type: str
    extension: str
    size: int
    width: int | None
    height: int | None
    sha256: str
    original_filename: str


def _bad(msg: str, status: int = 400, code: str = "invalid_media"):
    raise HTTPException(status, detail={"code": code, "message": msg})


def safe_display_name(name: str | None, fallback: str = "file") -> str:
    """The name shown in the UI. Never used on disk (files are stored under a random name)."""
    base = os.path.basename((name or "").replace("\\", "/")) or fallback
    base = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", base).strip(". ")
    return base[:200] or fallback


def sniff(head: bytes) -> tuple[str, str] | None:
    """(media_type, container) from the first bytes, or None if it is neither a supported image nor video."""
    if head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG\r\n\x1a\n") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image", "image"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "video", "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head[:80]:
        return "video", "webm"
    return None


def _valid_mp4(path: Path, size: int) -> bool:
    """Walk the top-level boxes. A cut-off upload (boxes running past the end of the file) is rejected."""
    seen = set()
    with open(path, "rb") as f:
        pos = 0
        while pos < size:
            f.seek(pos)
            hdr = f.read(16)
            if len(hdr) < 8:
                return False
            length, kind = int.from_bytes(hdr[:4], "big"), hdr[4:8]
            if length == 1:
                if len(hdr) < 16:
                    return False
                length = int.from_bytes(hdr[8:16], "big")
            elif length == 0:
                length = size - pos
            if length < 8 or pos + length > size:
                return False
            if pos == 0 and kind != b"ftyp":
                return False
            seen.add(kind)
            pos += length
    return b"ftyp" in seen and b"moov" in seen


def _check_image(path: Path, name: str) -> tuple[str, str, int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as img:
                fmt = img.format
                img.verify()
            with Image.open(path) as img:
                width, height = img.size
                img.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        _bad(f"'{name}' has too many pixels.")
    except Exception:
        _bad(f"'{name}' is not a valid image file.")
    if fmt not in IMAGE_FORMATS:
        _bad(f"'{name}' is {fmt or 'an unknown format'}. Use JPG, PNG or WEBP.")
    mime, ext = IMAGE_FORMATS[fmt]
    return mime, ext, width, height


def incoming_dir() -> Path:
    """Temporary folder for files being checked. With Supabase it is the system temp folder (the only writable
    place on hosts such as Vercel); locally it is next to the uploads so the final move is instant."""
    s = get_settings()
    d = Path(tempfile.gettempdir()) / "defect-display-incoming" if s.storage_mode == SUPABASE else s.upload_path / ".incoming"
    d.mkdir(parents=True, exist_ok=True)
    return d


def limit_bytes(media_type: str) -> int:
    s = get_settings()
    return (s.max_video_mb if media_type == "video" else s.max_upload_mb) * 1024 * 1024


def too_large(name: str, media_type: str):
    s = get_settings()
    what, mb = ("video", s.max_video_mb) if media_type == "video" else ("photo", s.max_upload_mb)
    _bad(f"'{name}' is larger than the {mb} MB limit for a {what}.", 413, "too_large")


def inspect_file(path: Path, name: str) -> ReceivedMedia:
    """Content-check a complete local file (type by its bytes, size limit, image / video structure).
    Used for files posted to the server and for files the browser uploaded straight to Supabase."""
    total = path.stat().st_size
    if total == 0:
        _bad(f"'{name}' is empty.")
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        kind = sniff(f.read(256))
        if kind is None:
            _bad(f"'{name}' is not a supported file. Use {ACCEPTED}.")
        if total > limit_bytes(kind[0]):
            too_large(name, kind[0])
        f.seek(0)
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return _checked(path, name, kind, total, digest.hexdigest())


def _checked(tmp: Path, name: str, kind: tuple[str, str], total: int, sha: str) -> ReceivedMedia:
    if kind[0] == "image":
        mime, ext, width, height = _check_image(tmp, name)
        return ReceivedMedia(tmp, "image", mime, ext, total, width, height, sha, name)
    if kind[1] == "mp4":
        if not _valid_mp4(tmp, total):
            _bad(f"'{name}' is not a complete MP4 video. Upload it again or re-export it.")
        problem = video_codec.tv_problem(tmp, name)  # the picture format inside, not the file name or type
        if problem:
            _bad(problem, code="unsupported_video_codec")
        return ReceivedMedia(tmp, "video", "video/mp4", ".mp4", total, None, None, sha, name)
    if total < 1024:
        _bad(f"'{name}' is not a complete WEBM video.")
    return ReceivedMedia(tmp, "video", "video/webm", ".webm", total, None, None, sha, name)


async def receive(upload: UploadFile) -> ReceivedMedia:
    """Stream, size-check and content-check one uploaded file. Raises HTTPException(400/413) when invalid."""
    name = safe_display_name(upload.filename)
    tmp = incoming_dir() / f"{uuid.uuid4().hex}.part"
    digest, total, kind, limit = hashlib.sha256(), 0, None, 0
    try:
        with open(tmp, "wb") as out:
            while chunk := await upload.read(CHUNK):
                if kind is None:
                    kind = sniff(chunk[:256])
                    if kind is None:
                        _bad(f"'{name}' is not a supported file. Use {ACCEPTED}.")
                    limit = limit_bytes(kind[0])
                total += len(chunk)
                if total > limit:
                    too_large(name, kind[0])
                digest.update(chunk)
                out.write(chunk)
        if total == 0 or kind is None:
            _bad(f"'{name}' is empty.")
        return _checked(tmp, name, kind, total, digest.hexdigest())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def new_key(complaint_id: int, extension: str) -> str:
    """Object path of a new file: the same layout as the local upload folder, under a random name."""
    return f"complaint_{complaint_id}/{uuid.uuid4().hex}{extension}"


def storage_failed(e: StorageError):
    raise HTTPException(502, detail={"code": "storage_unavailable", "message": str(e)}) from e


def commit(complaint_id: int, media: ReceivedMedia) -> tuple[str, str]:
    """Store a checked file under a random name in the active store. Returns (object path, store name)."""
    store = get_store()
    key = new_key(complaint_id, media.extension)
    if store.name == SUPABASE:
        try:
            store.put(key, media.tmp_path, media.mime_type)
        except StorageError as e:
            storage_failed(e)
        finally:
            media.tmp_path.unlink(missing_ok=True)
        return key, SUPABASE
    path = get_settings().upload_path / key
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(media.tmp_path), str(path))
    return key, LOCAL


def discard(media: ReceivedMedia) -> None:
    media.tmp_path.unlink(missing_ok=True)


def file_path(stored_filename: str) -> Path:
    try:
        return get_store(LOCAL).path(stored_filename)
    except StorageError:
        raise HTTPException(404)


def delete_stored(items: list[tuple[str, str]]) -> None:
    """Remove files of deleted rows: (object path, store name) pairs. Only the store the row points to is touched,
    so the local originals of migrated files stay as a backup."""
    by_store: dict[str, list[str]] = {}
    for key, backend in items:
        by_store.setdefault(backend or LOCAL, []).append(key)
    for backend, keys in by_store.items():
        try:
            get_store(backend).remove(keys)
        except Exception:  # noqa: BLE001 - never fail a delete that already happened in the database
            pass


def delete_files(stored_filenames: list[str]) -> None:
    """Older callers: local files only."""
    delete_stored([(n, LOCAL) for n in stored_filenames])


def serve(key: str, backend: str, mime: str, public: bool, fresh: bool = False):
    """Response for one stored file: the file itself (local) or a redirect to a short-lived signed link (Supabase).
    The address the TV and dashboards use (/api/media/<id>/file) never changes.
    fresh (the TV asks again after a failed playback): a newly signed link, and the redirect is never cached."""
    if (backend or LOCAL) == SUPABASE:
        store = get_store(SUPABASE)
        try:
            url = store.signed_url(key, fresh=True) if fresh else store.signed_url(key)
        except StorageError as e:
            storage_failed(e)
        if fresh:
            cache = "no-store"
        else:
            keep = max(0, min(store.remaining(key) - 60, 1800))  # the browser may reuse the redirect, never past the link's life
            cache = f"{'public' if public else 'private'}, max-age={keep}"
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": cache, "Referrer-Policy": "no-referrer"})
    path = file_path(key)
    if not path.exists():
        raise HTTPException(404)
    cache = "public, max-age=86400" if public else "private, max-age=300"
    return FileResponse(path, media_type=mime, headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff",
                                                        "Content-Disposition": "inline"})
