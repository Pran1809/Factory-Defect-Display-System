"""Convert ORM objects to API JSON. Never includes secrets or password hashes."""
from datetime import date
from .models import Complaint, ComplaintPhoto, DefectivePart, MediaAttachment
from sqlalchemy.orm import object_session

from .services.reference import notification_type_label
from .services.repeat import complaint_repeat
from .services.tafe_complaints import conflicts as tafe_conflicts, tafe_info
from .services.lifecycle import (
    approved_translation, current_for, overall_state, publish_blockers, text_of, translation_state,
)


def iso(dt):
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


def photo_json(p: ComplaintPhoto) -> dict:
    """Older photographs (kept for the historical /api/photos/ links)."""
    return {"id": p.id, "classification": p.classification, "url": f"/api/photos/{p.id}/file?v={p.sha256[:12]}",
            "original_filename": p.original_filename}


def media_json(m: MediaAttachment) -> dict:
    return {
        "id": m.id, "media_type": m.media_type, "url": f"/api/media/{m.id}/file?v={m.sha256[:12]}",
        "original_filename": m.original_filename, "mime_type": m.mime_type, "size_bytes": m.size_bytes,
        "width": m.width, "height": m.height, "label": m.label, "part_id": m.part_id, "sort_order": m.sort_order,
    }


# Historical fields of complaints created before parts existed. Kept and shown, never edited.
# The exception is quantity_supplied, which is on the form; it stays in this group because the screens read it here.
LEGACY = ("customer_name", "part_name", "part_number", "drawing_number", "machine_number", "batch_number",
          "quantity_supplied")


def legacy_json(c: Complaint) -> dict:
    d = {k: getattr(c, k) for k in LEGACY}
    d["product_id"] = d.pop("part_number")  # the old "Product ID"
    return d


def _tamil(t):
    return None if not t else {
        "id": t.id, "tamil_text": t.tamil_text, "source": t.source, "model_name": t.model_name,
        "is_approved": t.is_approved, "approved_at": iso(t.approved_at), "revoked_at": iso(t.revoked_at),
        "revoked_reason": t.revoked_reason, "created_at": iso(t.created_at),
        "auto_approved": bool(t.is_approved and t.approved_by_id is None and t.source == "ai"),
    }


def _hindi(t):
    return None if not t else {
        "id": t.id, "hindi_text": t.hindi_text, "source": t.source, "model_name": t.model_name,
        "is_approved": t.is_approved, "approved_at": iso(t.approved_at), "revoked_at": iso(t.revoked_at),
        "revoked_reason": t.revoked_reason, "created_at": iso(t.created_at),
        "auto_approved": bool(t.is_approved and t.approved_by_id is None and t.source == "ai"),
    }


def _tr_status(c: Complaint, p: DefectivePart, lang: str) -> dict:
    from .services.auto_translate import status
    st = status(c, p, lang)
    e = st["error"]
    return {"status": st["status"], "problems": st["problems"], "protected": st["protected"],
            "error": {"message": e["message"], "retryable": e.get("retryable", True), "at": e.get("at"),
                      "attempts": e.get("attempts", 1)} if e else None}


def _original_english(c: Complaint, p: DefectivePart, index: int) -> str | None:
    """TAFE's own English, when the description shown was tidied by AI (the TAFE part of a complaint made per
    notification; every TAFE defect of a grouped complaint)."""
    from .services.tafe_complaints import is_grouped, part_vals
    if is_grouped(c):
        if not p.tafe_values:
            return None
    elif index != 1 or not c.tafe_values:
        return None
    original = part_vals(c, p).get("part.description")
    return original if original and original.strip() != (p.description or "").strip() else None


def part_detail(c: Complaint, p: DefectivePart, index: int) -> dict:
    return {
        "id": p.id, "number": index, "part_number": p.part_number, "defect_category": p.defect_category,
        "description": p.description, "quantity_rejected": p.quantity_rejected,
        "media": [media_json(m) for m in c.media_for(p.id)],
        "translation": _tamil(current_for(p, "ta")), "translation_state": translation_state(c, p, "ta"),
        "hindi_translation": _hindi(current_for(p, "hi")), "hindi_translation_state": translation_state(c, p, "hi"),
        # pending | generated | approved | failed | needs_review, with reasons (see services/auto_translate)
        "hindi_status": _tr_status(c, p, "hi"), "tamil_status": _tr_status(c, p, "ta"),
        "original_english": _original_english(c, p, index),
        "occurrences": p.occurrences,
        "updated_at": iso(p.updated_at),
    }


def _delete_after(c: Complaint) -> str | None:
    from .services.tafe_groups import delete_after
    d = delete_after(c)
    return d.isoformat() if d else None


def _first_notification(c: Complaint) -> str | None:
    """A grouped complaint has no single notification number: show its earliest one (the list shows the rest)."""
    if not c.group_key:
        return None
    rows = c.tafe_notifications
    return min(rows, key=lambda n: (n.notification_date or date.max, n.id)).notification_no if rows else None


def _media_counts(items) -> dict:
    return {"images": sum(m.media_type == "image" for m in items), "videos": sum(m.media_type == "video" for m in items)}


def complaint_summary(c: Complaint) -> dict:
    cats = []
    for p in c.parts:
        if p.defect_category and p.defect_category not in cats:
            cats.append(p.defect_category)
    qty = [p.quantity_rejected for p in c.parts if p.quantity_rejected is not None]
    return {
        "id": c.id, "complaint_code": c.complaint_code, "complaint_type": c.complaint_type, "plant": c.plant,
        "part_count": len(c.parts), "part_numbers": [p.part_number for p in c.parts if p.part_number],
        "defect_categories": cats, "quantity_rejected": sum(qty) if qty else None,
        "inspection_date": c.inspection_date.isoformat() if c.inspection_date else None,
        "legacy": legacy_json(c), "media": _media_counts(c.media),
        "status": c.status_code, "status_label": c.status.label if c.status else c.status_code,
        "translation_state": overall_state(c, "ta"), "hindi_translation_state": overall_state(c, "hi"),
        "publishable": not publish_blockers(c),
        "source": c.source, "notification_no": c.notification_no or _first_notification(c),
        "notification_nos": [n.notification_no for n in c.tafe_notifications] if c.group_key else
                            ([c.notification_no] if c.notification_no else []),
        "notification_type": c.notification_type,
        "notification_type_label": notification_type_label(c.notification_type), "tips_level": c.tips_level,
        "part_name": c.part_name, "needs_photos": not any(m.media_type == "image" for m in c.media),
        "tafe_conflicts": len(tafe_conflicts(c)),
        "grouped": bool(c.group_key), "expires_at": iso(c.expires_at),
        "delete_after": _delete_after(c),
        "published_at": iso(c.published_at), "created_at": iso(c.created_at), "updated_at": iso(c.updated_at),
    }


def complaint_detail(c: Complaint) -> dict:
    return {
        "id": c.id, "complaint_code": c.complaint_code, "complaint_type": c.complaint_type, "plant": c.plant,
        "material": c.material, "customer_requirements": c.customer_requirements,
        "inspection_date": c.inspection_date.isoformat() if c.inspection_date else None,
        "quantity_supplied": c.quantity_supplied, "legacy": legacy_json(c),
        "parts": [part_detail(c, p, i) for i, p in enumerate(c.parts, 1)],
        "general_media": [media_json(m) for m in c.media_for(None)],
        "status": c.status_code, "status_label": c.status.label if c.status else c.status_code,
        "published_at": iso(c.published_at), "unpublished_at": iso(c.unpublished_at),
        "archived_at": iso(c.archived_at), "created_at": iso(c.created_at), "updated_at": iso(c.updated_at),
        "translation_state": overall_state(c, "ta"), "hindi_translation_state": overall_state(c, "hi"),
        "publish_blockers": publish_blockers(c),
        "source": c.source, "part_name": c.part_name, "batch_number": c.batch_number,
        "tafe": tafe_info(c, c.tafe_notification), "delete_after": _delete_after(c),
        "repeat": complaint_repeat(object_session(c), c) if object_session(c) else None,
    }


def event_json(e) -> dict:
    return {"id": e.id, "action": e.action, "from_status": e.from_status, "to_status": e.to_status,
            "note": e.note, "admin": e.admin.username if e.admin else None, "created_at": iso(e.created_at)}


def display_json(c: Complaint, repeats=None) -> dict:
    """The TV / public dashboard feed item. Translations appear only while approved and still matching.
    repeats: a RepeatIndex read once for the whole feed (services/repeat.py), so no queries per part."""
    parts = []
    for i, p in enumerate(c.parts, 1):
        ta, hi = approved_translation(c, p, "ta"), approved_translation(c, p, "hi")
        parts.append({
            "id": p.id, "number": i, "part_number": p.part_number, "defect_category": p.defect_category,
            "description": p.description, "quantity_rejected": p.quantity_rejected,
            "occurrences": p.occurrences if (p.occurrences or 0) > 1 else None,   # "reported N times" on the TV
            "tamil_text": text_of(ta) if ta else "", "hindi_text": text_of(hi) if hi else "",
            "media": [media_json(m) for m in c.media_for(p.id)],
        })
    return {
        "id": c.id, "complaint_code": c.complaint_code, "complaint_type": c.complaint_type, "plant": c.plant,
        "material": c.material, "customer_requirements": c.customer_requirements,
        "inspection_date": c.inspection_date.isoformat() if c.inspection_date else None,
        "legacy": legacy_json(c), "parts": parts,
        "general_media": [media_json(m) for m in c.media_for(None)],
        "published_at": iso(c.published_at), "updated_at": iso(c.updated_at),
        "source": c.source, "notification_no": c.notification_no or _first_notification(c),
        "notification_count": len(c.tafe_notifications) if c.group_key else (1 if c.notification_no else 0),
        "notification_type_label": notification_type_label(c.notification_type), "tips_level": c.tips_level,
        "repeat": complaint_repeat(object_session(c), c, repeats) if object_session(c) else None,
    }
