"""Multiple-Part complaints, per-part edits and explanations, and photo / video uploads."""
import os

import pytest

from app.config import get_settings

from .conftest import H, add_media, image_bytes, mp4_bytes, new_complaint, part, webm_bytes
from .test_workflow import HINDI_SHORT, TAMIL_SHORT, feed_item, published


def three(admin, **kw):
    r = new_complaint(admin, parts=3, complaint_type="multiple", **kw)
    assert r.status_code == 201, r.text
    return r.json()


def jpg(name="a.jpg", color=(200, 30, 30)):
    return (name, image_bytes(color=color), "image/jpeg")


def disk_files():
    base = get_settings().upload_path
    return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file() and ".incoming" not in p.parts}


def test_multiple_part_complaint_keeps_parts_and_media_separate(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = three(admin)
    cid, ids = d["id"], [p["id"] for p in d["parts"]]
    assert d["complaint_type"] == "multiple" and [p["number"] for p in d["parts"]] == [1, 2, 3]
    assert [p["part_number"] for p in d["parts"]] == ["PN-1", "PN-2", "PN-3"]

    # several photos and videos per part, uploaded in one request; new general (complaint-level) media is refused
    r = add_media(admin, cid, [jpg("p1a.jpg"), jpg("p1b.jpg"), ("clip1.mp4", mp4_bytes(), "video/mp4")], part_id=ids[0])
    assert r.status_code == 201, r.text
    r = add_media(admin, cid, [("p2.webp", image_bytes("WEBP"), "image/webp"), ("clip2.webm", webm_bytes(), "video/webm")], part_id=ids[1])
    assert r.status_code == 201, r.text
    r = add_media(admin, cid, [jpg("overview.jpg")])  # no part
    assert r.status_code == 400 and r.json()["code"] == "part_required"
    d = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    names = [[m["original_filename"] for m in p["media"]] for p in d["parts"]]
    assert names == [["p1a.jpg", "p1b.jpg", "clip1.mp4"], ["p2.webp", "clip2.webm"], []]
    assert d["general_media"] == []
    assert {m["media_type"] for m in d["parts"][0]["media"]} == {"image", "video"}

    # a Hindi and a Tamil explanation for every part, each from its own Claude call about that part only
    fake.mode = "ok"
    fake.requests.clear()
    for pid in ids:
        fake.reply = HINDI_SHORT
        assert admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H).status_code == 200
        assert admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H).status_code == 200
        fake.reply = TAMIL_SHORT
        assert admin.post(f"/api/admin/parts/{pid}/translation/generate", headers=H).status_code == 200
        assert admin.post(f"/api/admin/parts/{pid}/translation/approve", json={}, headers=H).status_code == 200
    assert len(fake.requests) == 6
    sent = [r["body"]["messages"][0]["content"] for r in fake.requests[::2]]
    for i, content in enumerate(sent, 1):
        assert f"Part Number: PN-{i}" in content and f"Defect {i} on the part." in content
        for j in (1, 2, 3):
            if j != i:
                assert f"Defect {j} on the part." not in content  # no other part leaks into this request

    item = published(admin, cid)
    assert [p["part_number"] for p in item["parts"]] == ["PN-1", "PN-2", "PN-3"]
    assert [[m["original_filename"] for m in p["media"]] for p in item["parts"]] == names
    assert all(p["hindi_text"] == HINDI_SHORT and p["tamil_text"] == TAMIL_SHORT for p in item["parts"])
    assert item["general_media"] == []
    # every file of a published complaint is public and served with the right type
    anon = admin.__class__(admin.app)
    for p in item["parts"]:
        for m in p["media"]:
            r = anon.get(m["url"])
            assert r.status_code == 200 and r.headers["content-type"].startswith(m["mime_type"])
            assert r.headers["x-content-type-options"] == "nosniff"


def test_editing_part_two_leaves_the_other_parts_unchanged(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = three(admin)
    cid, ids = d["id"], [p["id"] for p in d["parts"]]
    fake.mode, fake.reply = "ok", HINDI_SHORT
    for pid in ids:
        admin.post(f"/api/admin/parts/{pid}/hindi/generate", headers=H)
        admin.post(f"/api/admin/parts/{pid}/hindi/approve", json={}, headers=H)
    add_media(admin, cid, [jpg("keep1.jpg")], part_id=ids[0])
    add_media(admin, cid, [jpg("keep3.jpg")], part_id=ids[2])
    before = published(admin, cid)

    r = admin.put(f"/api/admin/parts/{ids[1]}", json={"description": "A completely new description for part two.",
                                                      "quantity_rejected": 99}, headers=H)
    assert r.status_code == 200 and r.json()["tamil_approval_revoked"] is True
    after = feed_item(admin, cid)
    assert after["parts"][0] == before["parts"][0] and after["parts"][2] == before["parts"][2]  # untouched
    p2 = after["parts"][1]
    assert p2["description"].startswith("A completely new") and p2["quantity_rejected"] == 99
    assert p2["hindi_text"] == ""  # only part 2's approval was withdrawn
    detail = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    assert [p["hindi_translation_state"] for p in detail["parts"]] == ["approved", "stale", "approved"]
    assert detail["status"] == "published"
    # only the fields that were sent change
    assert detail["parts"][1]["part_number"] == "PN-2" and detail["parts"][1]["defect_category"] == "Defect 2"
    # part 2 can be written again and approved without touching the rest
    fake.reply = HINDI_SHORT
    admin.post(f"/api/admin/parts/{ids[1]}/hindi/generate", headers=H)
    admin.post(f"/api/admin/parts/{ids[1]}/hindi/approve", json={}, headers=H)
    assert feed_item(admin, cid)["parts"][1]["hindi_text"] == HINDI_SHORT


def test_add_and_remove_parts(admin):
    d = three(admin)
    cid, ids = d["id"], [p["id"] for p in d["parts"]]
    add_media(admin, cid, [jpg("gone.jpg")], part_id=ids[1])
    add_media(admin, cid, [jpg("stays.jpg")], part_id=ids[0])
    before = disk_files()
    # add a fourth part to a published complaint; it shows up without disturbing the others
    published(admin, cid)
    r = admin.post(f"/api/admin/complaints/{cid}/parts", json=part(part_number="PN-4"), headers=H)
    assert r.status_code == 201 and [p["part_number"] for p in r.json()["parts"]] == ["PN-1", "PN-2", "PN-3", "PN-4"]
    assert [p["number"] for p in r.json()["parts"]] == [1, 2, 3, 4]
    # removing a part deletes ITS files only
    r = admin.delete(f"/api/admin/parts/{ids[1]}", headers=H)
    assert r.status_code == 200 and [p["part_number"] for p in r.json()["parts"]] == ["PN-1", "PN-3", "PN-4"]
    assert len(before - disk_files()) == 1 and len(disk_files() - before) == 0
    assert [m["original_filename"] for m in r.json()["parts"][0]["media"]] == ["stays.jpg"]
    assert [p["part_number"] for p in feed_item(admin, cid)["parts"]] == ["PN-1", "PN-3", "PN-4"]
    # a complaint always keeps at least one part
    for pid in [p["id"] for p in r.json()["parts"]][1:]:
        assert admin.delete(f"/api/admin/parts/{pid}", headers=H).status_code == 200
    last = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()["parts"][0]["id"]
    r = admin.delete(f"/api/admin/parts/{last}", headers=H)
    assert r.status_code == 409 and r.json()["code"] == "last_part"


def test_single_part_rules_and_type_switch(admin):
    s = new_complaint(admin, part_list=[part()]).json()
    assert s["complaint_type"] == "single"
    r = admin.post(f"/api/admin/complaints/{s['id']}/parts", json=part(), headers=H)
    assert r.status_code == 409 and r.json()["code"] == "single_part_only"
    # switch to Multiple-Part, add a part, and the way back is blocked while two parts exist
    assert admin.put(f"/api/admin/complaints/{s['id']}", json={"complaint_type": "multiple"}, headers=H).json()["complaint_type"] == "multiple"
    assert admin.post(f"/api/admin/complaints/{s['id']}/parts", json=part(), headers=H).status_code == 201
    r = admin.put(f"/api/admin/complaints/{s['id']}", json={"complaint_type": "single"}, headers=H)
    assert r.status_code == 409 and r.json()["code"] == "too_many_parts"
    # publish blockers are about parts
    assert admin.get(f"/api/admin/complaints/{s['id']}", headers=H).json()["publish_blockers"] == []


def test_media_validation(admin):
    d = new_complaint(admin, part_list=[part()]).json()
    cid, pid = d["id"], d["parts"][0]["id"]
    before = disk_files()

    def rejected(files, part_id=pid, status=400):
        r = add_media(admin, cid, files, part_id=part_id)
        assert r.status_code == status, r.text
        assert disk_files() == before  # nothing is kept from a failed upload
        return r.json()

    rejected([("evil.jpg", b"<script>alert(1)</script>", "image/jpeg")])
    rejected([("notes.pdf", b"%PDF-1.4 hello", "application/pdf")])
    rejected([("clip.mp4", mp4_bytes(truncated=True), "video/mp4")])      # cut-off upload is not a success
    rejected([("empty.jpg", b"", "image/jpeg")])
    rejected([("x.jpg", image_bytes(), "image/jpeg")], part_id=999999, status=404)
    other = new_complaint(admin, part_list=[part()]).json()
    rejected([("x.jpg", image_bytes(), "image/jpeg")], part_id=other["parts"][0]["id"], status=404)  # another complaint's part
    # one bad file rejects the whole request, even when the other files are fine
    rejected([jpg("fine.jpg"), ("bad.png", b"not a png", "image/png")])
    # path tricks in the file name cannot escape the upload folder
    r = add_media(admin, cid, [("../../etc/passwd.jpg", image_bytes(), "image/jpeg")], part_id=pid)
    assert r.status_code == 201
    m = r.json()["parts"][0]["media"][0]
    assert m["original_filename"] == "passwd.jpg" and ".." not in m["url"]
    assert all(".." not in f and f.startswith("complaint_") for f in disk_files() - before)
    # the server decides the type from the content, not from the name or the browser's claim
    r = add_media(admin, cid, [("holiday.png", image_bytes("JPEG"), "video/mp4")], part_id=pid)
    assert r.json()["parts"][0]["media"][-1]["mime_type"] == "image/jpeg"   # a JPEG is stored and served as a JPEG
    r = add_media(admin, cid, [("looks_like_a_photo.jpg", mp4_bytes(), "image/jpeg")], part_id=pid)
    last = r.json()["parts"][0]["media"][-1]
    assert last["media_type"] == "video" and last["mime_type"] == "video/mp4" and last["url"].startswith("/api/media/")


def test_configurable_limits(admin, monkeypatch):
    s = get_settings()
    d = new_complaint(admin, parts=2, complaint_type="multiple").json()
    cid, pid, other = d["id"], d["parts"][0]["id"], d["parts"][1]["id"]
    before = disk_files()
    monkeypatch.setattr(s, "max_video_mb", 1)
    r = add_media(admin, cid, [("big.mp4", mp4_bytes(size=1_200_000), "video/mp4")], part_id=pid)
    assert r.status_code == 413 and r.json()["code"] == "too_large" and "1 MB" in r.json()["message"]
    assert disk_files() == before
    assert add_media(admin, cid, [("ok.mp4", mp4_bytes(), "video/mp4")], part_id=pid).status_code == 201
    monkeypatch.setattr(s, "max_upload_mb", 1)
    r = add_media(admin, cid, [("noise.jpg", b"\xff\xd8\xff" + os.urandom(1_100_000), "image/jpeg")], part_id=pid)
    assert r.status_code == 413 and "1 MB" in r.json()["message"]
    monkeypatch.setattr(s, "max_upload_mb", 10)
    # counts are per part: 2 photos and 1 video at most
    monkeypatch.setattr(s, "max_images_per_part", 2)
    monkeypatch.setattr(s, "max_videos_per_part", 1)
    assert add_media(admin, cid, [jpg("1.jpg"), jpg("2.jpg")], part_id=pid).status_code == 201
    r = add_media(admin, cid, [jpg("3.jpg")], part_id=pid)
    assert r.status_code == 400 and r.json()["code"] == "too_many_files" and "photos" in r.json()["message"]
    r = add_media(admin, cid, [("2.mp4", mp4_bytes(), "video/mp4")], part_id=pid)
    assert r.status_code == 400 and "videos" in r.json()["message"]
    assert add_media(admin, cid, [jpg("x.jpg"), jpg("y.jpg"), ("v.mp4", mp4_bytes(), "video/mp4")], part_id=other).status_code == 201
    # each category of a part has its own count
    assert add_media(admin, cid, [jpg("i1.jpg"), jpg("i2.jpg"), ("iv.mp4", mp4_bytes(), "video/mp4")], part_id=pid, label="defective").status_code == 201
    r = add_media(admin, cid, [jpg("i3.jpg")], part_id=pid, label="defective")
    assert r.status_code == 400 and "INCORRECT" in r.json()["message"]
    assert add_media(admin, cid, [jpg("g.jpg")]).json()["code"] == "part_required"
    lim = admin.get("/api/admin/upload-limits", headers=H).json()
    assert lim["max_images_per_part"] == 2 and lim["max_videos_per_part"] == 1 and "video/webm" in lim["video_types"]
    assert lim["max_video_mb"] == 1 and lim["max_image_mb"] == 10


def test_delete_one_photo_and_one_video_leaves_the_rest(admin):
    before_all = disk_files()
    d = new_complaint(admin, parts=2, complaint_type="multiple").json()
    cid, p1, p2 = d["id"], d["parts"][0]["id"], d["parts"][1]["id"]
    add_media(admin, cid, [jpg("a.jpg"), jpg("b.jpg", (1, 2, 3)), ("v1.mp4", mp4_bytes(), "video/mp4"),
                           ("v2.webm", webm_bytes(), "video/webm")], part_id=p1)
    add_media(admin, cid, [jpg("other.jpg")], part_id=p2)
    d = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    media = {m["original_filename"]: m for m in d["parts"][0]["media"]}
    published(admin, cid)
    on_disk = disk_files()
    assert admin.delete(f"/api/admin/media/{media['a.jpg']['id']}", headers=H).status_code == 200
    r = admin.delete(f"/api/admin/media/{media['v1.mp4']['id']}", headers=H)
    assert [m["original_filename"] for m in r.json()["parts"][0]["media"]] == ["b.jpg", "v2.webm"]
    assert [m["original_filename"] for m in r.json()["parts"][1]["media"]] == ["other.jpg"]
    assert len(on_disk - disk_files()) == 2 and not (disk_files() - on_disk)
    anon = admin.__class__(admin.app)
    assert anon.get(media["b.jpg"]["url"]).status_code == 200 and anon.get(media["v2.webm"]["url"]).status_code == 200
    assert anon.get(media["a.jpg"]["url"]).status_code == 404  # gone
    assert admin.delete(f"/api/admin/media/{media['a.jpg']['id']}", headers=H).status_code == 404
    # deleting the complaint removes every file it owns
    assert admin.delete(f"/api/admin/complaints/{cid}", headers=H).status_code == 200
    assert disk_files() == before_all  # every file the complaint owned is gone


def test_media_access_and_video_range_requests(admin):
    d = new_complaint(admin, part_list=[part()]).json()
    cid, pid = d["id"], d["parts"][0]["id"]
    data = mp4_bytes(size=50_000)
    r = add_media(admin, cid, [("clip.mp4", data, "video/mp4")], part_id=pid)
    m = r.json()["parts"][0]["media"][0]
    anon = admin.__class__(admin.app)
    assert anon.get(m["url"]).status_code == 404                      # unpublished: hidden from the public
    got = admin.get(m["url"])                                          # administrators can preview it
    assert got.status_code == 200 and got.content == data
    admin.post(f"/api/admin/complaints/{cid}/publish", headers=H)
    full = anon.get(m["url"])
    assert full.status_code == 200 and full.headers["accept-ranges"] == "bytes" and full.content == data
    part_ = anon.get(m["url"], headers={"Range": "bytes=100-199"})    # what a video player sends
    assert part_.status_code == 206 and part_.content == data[100:200]
    assert part_.headers["content-range"] == f"bytes 100-199/{len(data)}"
    admin.post(f"/api/admin/complaints/{cid}/unpublish", headers=H)
    assert anon.get(m["url"]).status_code == 404                      # unpublishing hides the files again
    assert admin.__class__(admin.app).get("/api/admin/upload-limits", headers=H).status_code == 401
    assert anon.post(f"/api/admin/complaints/{cid}/media", files=[("files", jpg())], headers=H).status_code == 401
    assert anon.delete(f"/api/admin/media/{m['id']}", headers=H).status_code == 401


def test_each_language_alone_and_unchanged_feed_version(admin, fake_anthropic):
    fake, _ = fake_anthropic
    d = three(admin)
    cid, ids = d["id"], [p["id"] for p in d["parts"]]
    fake.mode = "ok"
    fake.reply = HINDI_SHORT                       # part 1: Hindi only
    admin.post(f"/api/admin/parts/{ids[0]}/hindi/generate", headers=H)
    admin.post(f"/api/admin/parts/{ids[0]}/hindi/approve", json={}, headers=H)
    fake.reply = TAMIL_SHORT                       # part 2: Tamil only; part 3: neither
    admin.post(f"/api/admin/parts/{ids[1]}/translation/generate", headers=H)
    admin.post(f"/api/admin/parts/{ids[1]}/translation/approve", json={}, headers=H)
    item = published(admin, cid)
    langs = [(bool(p["hindi_text"]), bool(p["tamil_text"])) for p in item["parts"]]
    assert langs == [(True, False), (False, True), (False, False)]
    # polling an unchanged feed gives the same version, so the TV never restarts its timers
    v1 = admin.get("/api/public/display").json()["version"]
    assert admin.get("/api/public/display").json()["version"] == v1
    admin.put(f"/api/admin/parts/{ids[2]}", json={"quantity_rejected": 77}, headers=H)
    assert admin.get("/api/public/display").json()["version"] != v1
    # an unapproved draft does not change what the TV receives
    v2 = admin.get("/api/public/display").json()["version"]
    fake.reply = HINDI_SHORT
    admin.post(f"/api/admin/parts/{ids[2]}/hindi/generate", headers=H)
    assert admin.get("/api/public/display").json()["version"] == v2


def test_plant_is_independent_of_product_id_and_listed(admin):
    d = new_complaint(admin, plant="Pune-02", part_list=[part()]).json()
    assert d["plant"] == "Pune-02" and d["legacy"]["product_id"] is None
    lst = admin.get("/api/admin/complaints?plant=Pune-02", headers=H).json()
    assert lst["total"] >= 1 and all(x["plant"] == "Pune-02" for x in lst["items"])
    assert "Pune-02" in admin.get("/api/admin/plants", headers=H).json()
    assert "Burr" in admin.get("/api/admin/defect-categories", headers=H).json()
    s = lst["items"][0]
    assert s["part_count"] == 1 and s["part_numbers"] == ["BR-2207"] and s["media"] == {"images": 0, "videos": 0}


def test_photo_marks(admin):
    """Photos AND videos get their category at upload and can be moved to the other category later (same part)."""
    d = three(admin)
    cid, pid = d["id"], d["parts"][0]["id"]
    r = admin.post(f"/api/admin/complaints/{cid}/media", data={"part_id": str(pid), "label": "correct"}, headers=H,
                   files=[("files", jpg("good.jpg")), ("files", ("v.mp4", mp4_bytes(), "video/mp4"))])
    assert r.status_code == 201, r.text
    photo, video = r.json()["parts"][0]["media"]
    assert (photo["label"], video["label"]) == ("correct", "correct")
    r = add_media(admin, cid, [jpg("plain.jpg")], part_id=pid, label=None)
    assert r.status_code == 400 and r.json()["code"] == "category_required"

    assert admin.post(f"/api/admin/complaints/{cid}/publish", headers=H).status_code == 200
    r = admin.put(f"/api/admin/media/{photo['id']}", json={"label": "defective"}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["media"][0]["label"] == "defective"
    assert feed_item(admin, cid)["parts"][0]["media"][0]["label"] == "defective"
    r = admin.put(f"/api/admin/media/{photo['id']}", json={"label": None}, headers=H)
    assert r.json()["parts"][0]["media"][0]["label"] is None
    actions = [e["action"] for e in admin.get(f"/api/admin/complaints/{cid}/history", headers=H).json()]
    assert actions.count("media_marked") == 2

    r = admin.put(f"/api/admin/media/{video['id']}", json={"label": "defective"}, headers=H)
    assert r.status_code == 200 and r.json()["parts"][0]["media"][1]["label"] == "defective"
    assert r.json()["parts"][0]["media"][1]["part_id"] == pid  # moving category never moves it to another part
    assert admin.put(f"/api/admin/media/{photo['id']}", json={"label": "maybe"}, headers=H).status_code == 422
    assert admin.put(f"/api/admin/media/{photo['id']}", json={}, headers=H).status_code == 422
    assert admin.put("/api/admin/media/999999", json={"label": "correct"}, headers=H).status_code == 404
    r = admin.post(f"/api/admin/complaints/{cid}/media", data={"part_id": str(pid), "label": "maybe"}, files=[("files", jpg())], headers=H)
    assert r.status_code == 422


def test_three_parts_each_keep_their_own_correct_and_incorrect_media(admin):
    """Part 1 shows only Part 1 media, Part 2 only Part 2, Part 3 only Part 3, each split into CORRECT / INCORRECT."""
    d = three(admin)
    cid, ids = d["id"], [p["id"] for p in d["parts"]]
    plan = {  # part index -> category -> files
        0: {"correct": [jpg("p1-ok-a.jpg", (10, 200, 10)), jpg("p1-ok-b.jpg", (11, 201, 11))],
            "defective": [jpg("p1-bad.jpg", (200, 10, 10)), ("p1-bad.mp4", mp4_bytes(), "video/mp4")]},
        1: {"correct": [("p2-ok.webp", image_bytes("WEBP", color=(12, 202, 12)), "image/webp"), ("p2-ok.webm", webm_bytes(), "video/webm")],
            "defective": [jpg("p2-bad-a.jpg", (201, 11, 11)), jpg("p2-bad-b.jpg", (202, 12, 12)), jpg("p2-bad-c.jpg", (203, 13, 13))]},
        2: {"correct": [jpg("p3-ok.jpg", (13, 203, 13))],
            "defective": [("p3-bad.png", image_bytes("PNG", color=(204, 14, 14)), "image/png")]},
    }
    for i, cats in plan.items():
        for label, files in cats.items():
            r = add_media(admin, cid, files, part_id=ids[i], label=label)
            assert r.status_code == 201, r.text

    def split(part):
        return {lab: sorted(m["original_filename"] for m in part["media"] if m["label"] == lab) for lab in ("correct", "defective")}

    expected = [{lab: sorted(f[0] for f in files) for lab, files in plan[i].items()} for i in range(3)]
    d = admin.get(f"/api/admin/complaints/{cid}", headers=H).json()
    assert [split(p) for p in d["parts"]] == expected
    for p in d["parts"]:  # every file carries its own complaint, part and category
        assert all(m["part_id"] == p["id"] and m["label"] in ("correct", "defective") for m in p["media"])
    assert d["general_media"] == []

    # the TV feed keeps the same separation
    item = published(admin, cid)
    assert [split(p) for p in item["parts"]] == expected
    for i, p in enumerate(item["parts"]):
        own = f"p{i + 1}-"
        assert all(m["original_filename"].startswith(own) for m in p["media"]), p["media"]

    # removing a file of Part 2 INCORRECT leaves every other part and category exactly as it was
    gone = next(m for m in d["parts"][1]["media"] if m["original_filename"] == "p2-bad-b.jpg")
    assert admin.delete(f"/api/admin/media/{gone['id']}", headers=H).status_code == 200
    expected[1]["defective"].remove("p2-bad-b.jpg")
    assert [split(p) for p in feed_item(admin, cid)["parts"]] == expected

    # a part id from another complaint is refused
    other = new_complaint(admin).json()
    r = add_media(admin, other["id"], [jpg("stray.jpg")], part_id=ids[0], label="correct")
    assert r.status_code == 404


def test_quantity_supplied_is_saved_edited_and_published(admin):
    d = new_complaint(admin, quantity_supplied=500).json()
    cid = d["id"]
    assert d["quantity_supplied"] == 500
    assert admin.post(f"/api/admin/complaints/{cid}/publish", headers=H).status_code == 200
    assert feed_item(admin, cid)["legacy"]["quantity_supplied"] == 500
    # an edit that does not mention it keeps it
    r = admin.put(f"/api/admin/complaints/{cid}", json={"plant": "Plant B"}, headers=H)
    assert r.json()["quantity_supplied"] == 500
    assert admin.put(f"/api/admin/complaints/{cid}", json={"quantity_supplied": 800}, headers=H).json()["quantity_supplied"] == 800
    assert admin.put(f"/api/admin/complaints/{cid}", json={"quantity_supplied": None}, headers=H).json()["quantity_supplied"] is None
    assert admin.put(f"/api/admin/complaints/{cid}", json={"quantity_supplied": -1}, headers=H).status_code == 422
    assert new_complaint(admin).json()["quantity_supplied"] is None
