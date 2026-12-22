"""Video picture-format check at upload: H.264 is accepted, HEVC (and other formats TVs may not play) is refused
with instructions. The file's own bytes decide, never its name or the browser's type."""
import shutil
import subprocess
from pathlib import Path

import pytest

from .conftest import H, add_media, mp4_bytes
from .test_supabase_storage import ask, bucket, done, rows, two_parts, use_fake  # noqa: F401 - fixtures

FFMPEG = shutil.which("ffmpeg")


def _write(tmp_path, data, name="v.mp4"):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# ---------------------------------------------------------------- the reader on its own

@pytest.mark.parametrize("codec,ok", [(b"avc1", True), (b"avc3", True), (b"hvc1", False), (b"hev1", False),
                                      (b"dvh1", False), (b"dvhe", False), (b"av01", False), (b"vp09", False),
                                      (b"mp4v", False)])
def test_codec_is_read_from_the_file(tmp_path, codec, ok):
    from app.services.video_codec import tv_problem, video_tracks
    p = _write(tmp_path, mp4_bytes(codec=codec))
    assert [t.codec for t in video_tracks(p)] == [codec.decode()]          # the sound track is not a picture track
    problem = tv_problem(p, "clip.mp4")
    assert (problem is None) is ok
    if not ok:
        assert "H.264" in problem and "Most Compatible" in problem and "clip.mp4" in problem
    if codec in (b"hvc1", b"hev1"):
        assert "HEVC (H.265)" in problem and "cannot play" in problem


def test_index_at_the_end_and_quicktime_files_are_read(tmp_path):
    from app.services.video_codec import tv_problem, video_tracks
    assert tv_problem(_write(tmp_path, mp4_bytes(moov_last=True)), "a.mp4") is None   # not 'fast start'
    hevc_last = _write(tmp_path, mp4_bytes(codec=b"hvc1", moov_last=True), "b.mp4")
    assert "HEVC" in tv_problem(hevc_last, "b.mp4")
    qt = mp4_bytes().replace(b"isom\x00\x00\x02\x00isomiso2mp41", b"qt  \x00\x00\x02\x00qt  qt  qt  ")
    assert [t.codec for t in video_tracks(_write(tmp_path, qt, "c.mov"))] == ["avc1"]   # iPhone .MOV layout


def test_sound_only_and_damaged_files_are_refused(tmp_path):
    from app.services.video_codec import tv_problem
    assert "no video picture" in tv_problem(_write(tmp_path, mp4_bytes(video=False)), "song.mp4")
    data = bytearray(mp4_bytes())
    at = data.index(b"trak") - 4
    data[at:at + 4] = (10 ** 7).to_bytes(4, "big")                         # a track that runs past the file
    assert "could not be read" in tv_problem(_write(tmp_path, bytes(data)), "bad.mp4")


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg is not installed here")
@pytest.mark.parametrize("args,tag,ok", [
    (["-c:v", "libx264", "-pix_fmt", "yuv420p"], None, True),
    (["-c:v", "libx265", "-pix_fmt", "yuv420p"], "hvc1", False),                 # iPhone 'High Efficiency'
    (["-c:v", "libx265", "-pix_fmt", "yuv420p"], None, False),                   # hev1 (some Android phones)
])
def test_real_encoded_videos(tmp_path, args, tag, ok):
    from app.services.video_codec import tv_problem
    out = tmp_path / "real.mp4"
    cmd = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15:duration=1",
           "-f", "lavfi", "-i", "sine=duration=1", "-shortest", *args, "-c:a", "aac"]
    if tag:
        cmd += ["-tag:v", tag]
    if "libx265" in args:
        cmd += ["-x265-params", "log-level=error"]
    subprocess.run([*cmd, "-y", str(out)], check=True, timeout=120)
    assert (tv_problem(out, "real.mp4") is None) is ok


# ---------------------------------------------------------------- both upload paths

def test_upload_refuses_hevc_whatever_its_name_and_type(admin):
    from .conftest import new_complaint
    r = new_complaint(admin)
    cid, pid = r.json()["id"], r.json()["parts"][0]["id"]
    r = add_media(admin, cid, [("phone.mp4", mp4_bytes(codec=b"hvc1"), "video/mp4")], part_id=pid)
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "unsupported_video_codec" and "HEVC" in body["message"] and "Most Compatible" in body["message"]
    # nothing was recorded for the refused file
    files = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    assert not any(m["original_filename"] == "phone.mp4" for m in files.get("media", []))
    assert add_media(admin, cid, [("ok.mp4", mp4_bytes(), "video/mp4")], part_id=pid).status_code == 201


def test_direct_upload_refuses_hevc_and_removes_it_from_the_bucket(admin, bucket):  # noqa: F811
    cid, (p1, _) = two_parts(admin)
    link = ask(admin, cid, p1, name="iphone.mp4").json()
    bucket.browser_put(link["path"], mp4_bytes(codec=b"hev1"))
    r = done(admin, cid, link["ticket"])
    assert r.status_code == 400 and r.json()["code"] == "unsupported_video_codec"
    assert link["path"] not in bucket.objects and rows(cid) == []
    link = ask(admin, cid, p1, name="ok.mp4").json()
    bucket.browser_put(link["path"], mp4_bytes())
    assert done(admin, cid, link["ticket"]).status_code == 201 and len(rows(cid)) == 1
