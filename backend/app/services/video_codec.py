"""Which picture format (codec) an MP4 / MOV video uses, read from the file itself.

The factory TVs (Silk on Fire TV and similar TV browsers) play H.264 video reliably. Many phones record in HEVC
(H.265, "High Efficiency") by default; a TV browser that cannot decode it shows a black box although the length
is known. So uploads are checked here and HEVC is refused with instructions.

How: an MP4 / MOV file is a tree of 'boxes'. Every track has a handler ('vide' for pictures) and a sample
description ('stsd') whose first entry names the codec: avc1 / avc3 = H.264, hvc1 / hev1 = HEVC, dvh1 / dvhe =
Dolby Vision (HEVC based), av01 = AV1, vp09 = VP9. Only box headers are read (with seek), never the video data,
so it is fast for large files. Plain Python, no extra package or program, so it also works on Vercel.
The extension and the browser's file type are not trusted; only these bytes are.
"""
from dataclasses import dataclass
from pathlib import Path

H264 = {"avc1", "avc3"}
HEVC = {"hvc1", "hev1", "dvh1", "dvhe"}
NAMES = {"avc1": "H.264", "avc3": "H.264", "hvc1": "HEVC (H.265)", "hev1": "HEVC (H.265)",
         "dvh1": "Dolby Vision HEVC", "dvhe": "Dolby Vision HEVC", "av01": "AV1", "vp09": "VP9", "vp08": "VP8",
         "mp4v": "MPEG-4 Part 2", "encv": "an encrypted format", "s263": "H.263", "jpeg": "Motion JPEG",
         "mjpa": "Motion JPEG", "apcn": "Apple ProRes", "apch": "Apple ProRes", "apcs": "Apple ProRes",
         "apco": "Apple ProRes", "ap4h": "Apple ProRes"}
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}
MAX_BOXES = 20000  # a damaged or hostile file cannot keep the reader busy


class VideoFormatError(ValueError):
    """The file's box structure cannot be read."""


@dataclass
class VideoTrack:
    codec: str          # four letters from the file, e.g. 'avc1'

    @property
    def name(self) -> str:
        return NAMES.get(self.codec, f"'{self.codec}'")

    @property
    def is_h264(self) -> bool:
        return self.codec in H264

    @property
    def is_hevc(self) -> bool:
        return self.codec in HEVC


def _boxes(f, start: int, end: int, budget: list):
    """(type, payload start, box end) of the boxes between start and end."""
    pos = start
    while pos + 8 <= end:
        budget[0] -= 1
        if budget[0] < 0:
            raise VideoFormatError("too many boxes")
        f.seek(pos)
        hdr = f.read(16)
        if len(hdr) < 8:
            raise VideoFormatError("cut off")
        size, kind, head = int.from_bytes(hdr[:4], "big"), hdr[4:8], 8
        if size == 1:
            if len(hdr) < 16:
                raise VideoFormatError("cut off")
            size, head = int.from_bytes(hdr[8:16], "big"), 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            raise VideoFormatError("box runs past its parent")
        yield kind, pos + head, pos + size
        pos += size


def _track(f, start: int, end: int, budget: list) -> tuple[str | None, str | None]:
    """(handler, first sample entry) of one 'trak' box."""
    handler = codec = None
    stack = [(start, end)]
    while stack:
        a, b = stack.pop()
        for kind, p, e in _boxes(f, a, b, budget):
            if kind == b"hdlr" and e - p >= 12:
                f.seek(p + 8)                       # version+flags (4), pre_defined (4), handler type (4)
                handler = f.read(4).decode("latin-1")
            elif kind == b"stsd" and e - p >= 16:
                f.seek(p + 4)                       # version+flags (4), entry count (4), first entry: size, type
                count = int.from_bytes(f.read(4), "big")
                f.seek(p + 12)
                if count:
                    codec = f.read(4).decode("latin-1")
            elif kind in CONTAINERS:
                stack.append((p, e))
    return handler, codec


def video_tracks(path: Path) -> list[VideoTrack]:
    """The picture tracks of an MP4 / MOV file (in file order). Raises VideoFormatError for an unreadable file."""
    size = Path(path).stat().st_size
    budget = [MAX_BOXES]
    found = []
    with open(path, "rb") as f:
        for kind, p, e in _boxes(f, 0, size, budget):
            if kind != b"moov":
                continue
            for kind2, p2, e2 in _boxes(f, p, e, budget):
                if kind2 == b"trak":
                    handler, codec = _track(f, p2, e2, budget)
                    if handler == "vide" and codec:
                        found.append(VideoTrack(codec))
    return found


HOW_TO_RECORD = ("Record or export it as H.264 MP4: on an iPhone set Settings > Camera > Formats > 'Most Compatible'; "
                 "on Android turn off 'HEVC' / 'High efficiency video' in the camera settings; or convert the file "
                 "to H.264 MP4 before adding it.")


def tv_problem(path: Path, name: str) -> str | None:
    """None if the TVs can play this video's picture format, otherwise the message for the person uploading it."""
    try:
        tracks = video_tracks(path)
    except (VideoFormatError, OSError):
        return f"'{name}' could not be read as a video. Upload it again or re-export it as H.264 MP4."
    if not tracks:
        return f"'{name}' has no video picture (only sound or other data). {HOW_TO_RECORD}"
    bad = next((t for t in tracks if not t.is_h264), None)
    if bad is None:
        return None
    if bad.is_hevc:
        return (f"'{name}' is recorded in {bad.name}, which the factory TV cannot play (it shows a black box). "
                f"{HOW_TO_RECORD}")
    return f"'{name}' uses the {bad.name} video format, which the factory TV may not play. {HOW_TO_RECORD}"
