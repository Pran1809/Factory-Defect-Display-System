"""Photo and video validation and storage.

Files are streamed to a temporary file (never held fully in memory), checked by their CONTENT (not by the
name or the browser-supplied type), and only then moved into the upload folder under a random name.
A failed or invalid upload leaves nothing behind. Original files are kept byte-for-byte.
"""
import hashlib
import os
import re
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, UploadFile
from PIL import Image

from ..config import get_settings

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


async def receive(upload: UploadFile) -> ReceivedMedia:
    """Stream, size-check and content-check one uploaded file. Raises HTTPException(400/413) when invalid."""
    s = get_settings()
    name = safe_display_name(upload.filename)
    incoming = s.upload_path / ".incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    tmp = incoming / f"{uuid.uuid4().hex}.part"
    digest, total, kind, limit = hashlib.sha256(), 0, None, 0
    try:
        with open(tmp, "wb") as out:
            while chunk := await upload.read(CHUNK):
                if kind is None:
                    kind = sniff(chunk[:256])
                    if kind is None:
                        _bad(f"'{name}' is not a supported file. Use {ACCEPTED}.")
                    limit = (s.max_video_mb if kind[0] == "video" else s.max_upload_mb) * 1024 * 1024
                total += len(chunk)
                if total > limit:
                    what = "video" if kind[0] == "video" else "photo"
                    mb = s.max_video_mb if kind[0] == "video" else s.max_upload_mb
                    _bad(f"'{name}' is larger than the {mb} MB limit for a {what}.", 413, "too_large")
                digest.update(chunk)
                out.write(chunk)
        if total == 0 or kind is None:
            _bad(f"'{name}' is empty.")
        if kind[0] == "image":
            mime, ext, width, height = _check_image(tmp, name)
            return ReceivedMedia(tmp, "image", mime, ext, total, width, height, digest.hexdigest(), name)
        if kind[1] == "mp4":
            if not _valid_mp4(tmp, total):
                _bad(f"'{name}' is not a complete MP4 video. Upload it again or re-export it.")
            return ReceivedMedia(tmp, "video", "video/mp4", ".mp4", total, None, None, digest.hexdigest(), name)
        if total < 1024:
            _bad(f"'{name}' is not a complete WEBM video.")
        return ReceivedMedia(tmp, "video", "video/webm", ".webm", total, None, None, digest.hexdigest(), name)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def commit(complaint_id: int, media: ReceivedMedia) -> str:
    """Move the checked file into place under a random name; returns the path relative to the upload folder."""
    rel = f"complaint_{complaint_id}/{uuid.uuid4().hex}{media.extension}"
    path = get_settings().upload_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(media.tmp_path, path)
    return rel


def discard(media: ReceivedMedia) -> None:
    media.tmp_path.unlink(missing_ok=True)


def file_path(stored_filename: str) -> Path:
    base = get_settings().upload_path.resolve()
    p = (base / stored_filename).resolve()
    if base not in p.parents:
        raise HTTPException(404)
    return p


def delete_files(stored_filenames: list[str]) -> None:
    for name in stored_filenames:
        try:
            file_path(name).unlink(missing_ok=True)
        except Exception:
            pass
