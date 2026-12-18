"""TAFE notification -> complaint, with field locks.

A complaint made from TAFE keeps, per field, the last value TAFE gave (tafe_values). When a person edits a field,
that field is LOCKED: later syncs never overwrite it. If TAFE later changes a locked field, the new TAFE value is
kept as a CONFLICT and the person chooses: use TAFE's value, or keep their own.
"""
import json
import logging
from datetime import date, datetime

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import DRAFT, PUBLISHED, SINGLE, TAFE, Complaint, DefectivePart, HindiTranslation, TafeNotification, TamilTranslation
from .lifecycle import (current_for, next_complaint_code, record_event, revoke_approval_if_changed, source_hash,
                        upgrade_legacy_hashes)
from .reference import notification_type_label, plant_label
from .tafe.jsf import clean_lot

log = logging.getLogger("tafe_complaints")

PENDING_DESC = "[Waiting for TAFE details] The defect description has not been read from TAFE Channel yet."
COMPLAINT_FIELDS = ("plant", "inspection_date", "part_name", "batch_number")
PART_FIELDS = ("part_number", "description", "quantity_rejected", "defect_category")
LABELS = {"plant": "Plant", "inspection_date": "Notification date", "part_name": "Part name", "batch_number": "Lot no.",
          "part.part_number": "Part number", "part.description": "Defect description",
          "part.quantity_rejected": "Rejected quantity", "part.defect_category": "Defect category"}


def jload(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def jdump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def defect_text(n: TafeNotification) -> str:
    defects = [d for d in jload(n.defect_texts, []) if d]
    if len(defects) > 1:
        return " ".join(f"{i}) {d}" for i, d in enumerate(defects, 1))
    return defects[0] if defects else ""


def values_from(n: TafeNotification) -> dict:
    """What TAFE says, per complaint field."""
    return {
        "plant": plant_label(n.plant),
        "inspection_date": n.notification_date.isoformat() if n.notification_date else None,
        "part_name": n.part_desc or None,
        "batch_number": clean_lot(n.lot_no),
        "part.part_number": n.part_number or None,
        "part.description": defect_text(n) or None,
        "part.quantity_rejected": n.qty,
    }


# ---------------------------------------------------------------- one defect's TAFE state
# A complaint made per notification (before the weekly grouping) keeps everything in Complaint.tafe_values with
# keys "part.description" etc. (its one part). A GROUPED complaint (group_key set) keeps the complaint fields there and
# each defect's TAFE values in DefectivePart.tafe_values; locks and conflicts of a defect field are stored on the
# complaint as "part.description@<part id>".

def is_grouped(c: Complaint) -> bool:
    return bool(c.group_key)


def pkey(c: Complaint, part: DefectivePart, key: str) -> str:
    """The lock / conflict key of a defect field."""
    return f"{key}@{part.id}" if is_grouped(c) and key.startswith("part.") else key


def split_key(key: str) -> tuple[str, int | None]:
    base, _, pid = key.partition("@")
    return base, (int(pid) if pid.isdigit() else None)


def part_vals(c: Complaint, part: DefectivePart | None) -> dict:
    if is_grouped(c) and part is not None:
        return jload(part.tafe_values, {})
    return jload(c.tafe_values, {})


def save_part_vals(c: Complaint, part: DefectivePart, vals: dict) -> None:
    if is_grouped(c):
        part.tafe_values = jdump(vals)
    else:
        c.tafe_values = jdump(vals)


def tafe_parts(c: Complaint) -> list[DefectivePart]:
    """The defects that carry TAFE values: the first part of a per-notification complaint, every TAFE issue of a
    grouped one (a part a person added by hand has none)."""
    if is_grouped(c):
        return [p for p in c.parts if p.tafe_values]
    return c.parts[:1] if c.parts and c.tafe_values else []


def label_of(c: Complaint, key: str) -> str:
    base, pid = split_key(key)
    text = LABELS.get(base, base)
    if pid is not None:
        n = next((i for i, p in enumerate(c.parts, 1) if p.id == pid), None)
        text += f" (defect {n})" if n else ""
    return text


def part_of(c: Complaint, key: str) -> DefectivePart | None:
    base, pid = split_key(key)
    if pid is not None:
        return next((p for p in c.parts if p.id == pid), None)
    return c.parts[0] if c.parts else None


def _get(c: Complaint, part: DefectivePart, key: str):
    key = split_key(key)[0]
    if key.startswith("part."):
        return getattr(part, key[5:])
    v = getattr(c, key)
    return v.isoformat() if isinstance(v, date) else v


def _set(c: Complaint, part: DefectivePart, key: str, value) -> None:
    key = split_key(key)[0]
    if key.startswith("part."):
        if key == "part.description" and not value:
            value = PENDING_DESC
        setattr(part, key[5:], value)
        part.updated_at = utcnow()
    elif key == "inspection_date":
        c.inspection_date = date.fromisoformat(value) if value else None
    else:
        setattr(c, key, value)


def locked(c: Complaint) -> set:
    return set(jload(c.locked_fields, []))


def conflicts(c: Complaint) -> dict:
    return jload(c.tafe_conflicts, {})


_LOOKUP = object()


def unchanged(c: Complaint, n: TafeNotification) -> bool:
    """True when TAFE says exactly what it said at the complaint's last sync: applying it would change nothing."""
    prev = jload(c.tafe_values, {})
    return (all(prev.get(k) == v for k, v in values_from(n).items())
            and c.notification_type == n.notification_type and c.tips_level == n.tips_level
            and c.tafe_status == n.status and n.complaint_id == c.id)


def apply_notification(db: Session, n: TafeNotification, complaint=_LOOKUP) -> tuple[Complaint, bool, list[str]]:
    """Create or update the complaint of one notification. Returns (complaint, created, changed field keys).
    `complaint`: the notification's complaint when the caller has already loaded it (None: it has none yet)."""
    vals = values_from(n)
    if complaint is not _LOOKUP:
        c = complaint
    else:
        c = db.get(Complaint, n.complaint_id) if n.complaint_id else None
        if c is None:
            c = db.query(Complaint).filter(Complaint.notification_no == n.notification_no).one_or_none()
    created = c is None
    now = utcnow()
    if created:
        c = Complaint(source=TAFE, complaint_type=SINGLE, status_code=DRAFT, notification_no=n.notification_no,
                      complaint_code=next_complaint_code(db, datetime.now().year))
        part = DefectivePart(sort_order=0, description=PENDING_DESC)
        c.parts = [part]
        for k, v in vals.items():
            _set(c, part, k, v)
        meta = {"_ai_pending": bool(vals["part.description"])}
        c.tafe_values = jdump({**vals, **meta})
        db.add(c)
        db.flush()
        record_event(db, c, "created_from_tafe", None, None, DRAFT,
                     note=f"Created automatically from TAFE Channel notification {n.notification_no}")
        changed = list(vals)
    else:
        part = c.parts[0] if c.parts else None
        if part is None:
            part = DefectivePart(sort_order=0, description=PENDING_DESC)
            c.parts.append(part)
        prev = jload(c.tafe_values, {})
        lock, conf = locked(c), conflicts(c)
        changed = []
        upgrade_legacy_hashes(c)   # before TAFE changes any field: background-field updates keep translations valid
        for k, v in vals.items():
            if prev.get(k) == v:
                continue
            if k in lock:
                if _get(c, part, k) != v:
                    conf[k] = {"tafe": v, "previous_tafe": prev.get(k)}
            else:
                _set(c, part, k, v)
                changed.append(k)
                if k == "part.description":
                    prev["_ai_pending"] = bool(v)
                    if v:
                        prev.pop("_desc_estimated", None)
            prev[k] = v
        c.tafe_values = jdump(prev)
        c.tafe_conflicts = jdump(conf) if conf else None
        if changed:
            revoke_approval_if_changed(db, c, None)
            record_event(db, c, "tafe_updated", None,
                         note=("Updated from TAFE Channel: " + ", ".join(LABELS.get(k, k) for k in changed))[:500])
            c.updated_at = now
    c.notification_type = n.notification_type
    c.tips_level = n.tips_level
    c.tafe_status = n.status
    c.tafe_synced_at = now
    n.complaint_id = c.id
    return c, created, changed


def ai_process(db: Session, c: Complaint, translate: bool = True) -> list[str]:
    """Tidy the TAFE text with AI, choose a category, and draft Hindi and Tamil (not approved). Returns warnings.
    Every TAFE defect of the complaint that waits for it is processed (one for a per-notification complaint)."""
    from .ai_assist import tidy_defect
    warnings, done = [], []
    lock = locked(c)
    for part in tafe_parts(c):
        vals = part_vals(c, part)
        original = vals.get("part.description")
        if not (vals.get("_ai_pending") and original):
            continue
        res = tidy_defect(original, c.part_name, part.part_number, notification_type_label(c.notification_type),
                          context=explain_context(db, c, part))
        warnings += res.warnings
        if pkey(c, part, "part.description") not in lock and res.used_ai:
            part.description = res.description
        if pkey(c, part, "part.defect_category") not in lock and res.category:
            part.defect_category = res.category
        vals["_ai_pending"] = False
        vals["_ai_warnings"] = res.warnings
        vals["_description_by_ai"] = res.used_ai
        vals["_desc_v"] = DESC_VERSION
        save_part_vals(c, part, vals)
        part.updated_at = utcnow()
        done.append(part)
        db.flush()
    if translate:
        from .auto_translate import auto_translate
        targets = done or tafe_parts(c) or c.parts[:1]
        warnings += auto_translate(db, c, targets, None)
    return warnings


DESC_VERSION = 3  # 3: defect + why it is a problem, max 2 TV lines (2: longer explanation, 1: one sentence)


def part_notifications(c: Complaint, part: DefectivePart) -> list[TafeNotification]:
    """The TAFE notifications counted in this defect."""
    if is_grouped(c):
        return [n for n in c.tafe_notifications if n.part_id == part.id]
    n = c.tafe_notification
    return [n] if n is not None else []


def explain_context(db: Session, c: Complaint, part: DefectivePart) -> list[str]:
    """Facts the AI may use to say why the defect is a problem: where TAFE found it and how many."""
    ns = part_notifications(c, part)
    out = []
    kinds = sorted({n.rejection_type for n in ns if n.rejection_type})
    if kinds:
        out.append("Where TAFE found it: " + ", ".join(kinds))
    if c.plant:
        out.append(f"TAFE plant: {plant_label(c.plant) or c.plant}")
    if part.quantity_rejected is not None:
        out.append(f"Rejected quantity: {part.quantity_rejected}")
    if len(ns) > 1:
        out.append(f"Reported by TAFE {len(ns)} times")
    return out


def needs_upgrade(c: Complaint) -> bool:
    """TAFE text tidied by an older, shorter prompt: write the fuller version (unless a person edited it)."""
    lock = locked(c)
    for part in tafe_parts(c):
        vals = part_vals(c, part)
        if (vals.get("part.description") and not vals.get("_ai_pending") and vals.get("_desc_v", 1) < DESC_VERSION
                and pkey(c, part, "part.description") not in lock):
            return True
    return False


def mark_upgrade(c: Complaint) -> None:
    """Queue the defects written by an older prompt for a rewrite (needs_upgrade)."""
    lock = locked(c)
    for part in tafe_parts(c):
        vals = part_vals(c, part)
        if (vals.get("part.description") and not vals.get("_ai_pending") and vals.get("_desc_v", 1) < DESC_VERSION
                and pkey(c, part, "part.description") not in lock):
            vals["_ai_pending"] = True
            save_part_vals(c, part, vals)


def needs_ai(c: Complaint) -> bool:
    return any(part_vals(c, p).get("_ai_pending") for p in tafe_parts(c))


# ---------------------------------------------------------------- person edits

def lock_fields(c: Complaint, keys: list[str], part: DefectivePart | None = None) -> None:
    """A person edited these fields: later syncs keep the person's value. `part`: the defect the part.* keys
    belong to (needed for grouped complaints, whose every defect has its own TAFE values)."""
    if c.source != TAFE or not keys:
        return
    if part is not None:
        keys = [pkey(c, part, k) for k in keys]
    lock = locked(c) | set(keys)
    c.locked_fields = jdump(sorted(lock))
    conf = conflicts(c)
    for k in keys:
        conf.pop(k, None)
    c.tafe_conflicts = jdump(conf) if conf else None


def use_tafe_value(db: Session, c: Complaint, key: str, admin_id: int) -> None:
    base, pid = split_key(key)
    part = part_of(c, key)
    if part is None:
        raise KeyError(key)
    vals = part_vals(c, part) if base.startswith("part.") else jload(c.tafe_values, {})
    if base not in vals:
        raise KeyError(key)
    conf = conflicts(c)
    value = conf.get(key, {}).get("tafe", vals.get(base))
    upgrade_legacy_hashes(c)
    _set(c, part, key, value)
    lock = locked(c)
    lock.discard(key)
    c.locked_fields = jdump(sorted(lock)) if lock else None
    conf.pop(key, None)
    c.tafe_conflicts = jdump(conf) if conf else None
    revoke_approval_if_changed(db, c, admin_id)
    record_event(db, c, "tafe_value_used", admin_id, note=f"{label_of(c, key)}: TAFE value restored")


def keep_mine(db: Session, c: Complaint, key: str, admin_id: int) -> None:
    conf = conflicts(c)
    conf.pop(key, None)
    c.tafe_conflicts = jdump(conf) if conf else None
    record_event(db, c, "tafe_change_ignored", admin_id, note=f"{label_of(c, key)}: kept the edited value")


def _notification_json(n: TafeNotification) -> dict:
    return {
        "notification_no": n.notification_no, "notification_date": n.notification_date.isoformat() if n.notification_date else None,
        "notification_type": n.notification_type, "tips_level": n.tips_level, "status": n.status,
        "plant_code": n.plant, "qty": n.qty, "uom": n.uom, "lot_no": n.lot_no, "priority_type": n.priority_type,
        "rejection_type": n.rejection_type, "defects": jload(n.defect_texts, []), "detail": jload(n.detail, {}),
        "resp_days": jload(n.resp_days, {}),
        "details_fetched_at": n.details_fetched_at.isoformat(timespec="seconds") + "Z" if n.details_fetched_at else None,
        "details_error": n.details_error,
    }


def tafe_info(c: Complaint, n: TafeNotification | None) -> dict | None:
    if c.source != TAFE:
        return None
    vals = jload(c.tafe_values, {})
    keys = set(locked(c)) | set(conflicts(c))
    out = {
        "notification_no": c.notification_no, "notification_type": c.notification_type,
        "notification_type_label": notification_type_label(c.notification_type), "tips_level": c.tips_level,
        "status": c.tafe_status, "synced_at": c.tafe_synced_at.isoformat(timespec="seconds") + "Z" if c.tafe_synced_at else None,
        "values": {k: v for k, v in vals.items() if not k.startswith("_")},
        "labels": {**LABELS, **{k: label_of(c, k) for k in keys}}, "locked": sorted(locked(c)), "conflicts": conflicts(c),
        "ai_warnings": vals.get("_ai_warnings") or [], "description_by_ai": bool(vals.get("_description_by_ai")),
        "ai_pending": bool(vals.get("_ai_pending")),
        "description_estimated": bool(vals.get("_desc_estimated")),
        "estimate": vals.get("_estimate"),
        "notification": None if n is None else _notification_json(n),
        "grouped": is_grouped(c),
        "expires_at": c.expires_at.isoformat(timespec="seconds") + "Z" if c.expires_at else None,
    }
    if is_grouped(c):
        issues = []
        for i, p in enumerate(c.parts, 1):
            if not p.tafe_values:
                continue
            pv = jload(p.tafe_values, {})
            issues.append({
                "part_id": p.id, "number": i, "occurrences": p.occurrences or 0,
                "values": {k: v for k, v in pv.items() if not k.startswith("_")},
                "ai_warnings": pv.get("_ai_warnings") or [], "description_by_ai": bool(pv.get("_description_by_ai")),
                "ai_pending": bool(pv.get("_ai_pending")), "description_estimated": bool(pv.get("_desc_estimated")),
                "estimate": pv.get("_estimate"),
                "notifications": [_notification_json(x) for x in part_notifications(c, p)],
            })
        out["issues"] = issues
        out["notification_count"] = sum(len(i["notifications"]) for i in issues)
        out["ai_pending"] = any(i["ai_pending"] for i in issues)
    return out


def discard_complaint(db: Session, c: Complaint) -> list[tuple[str, str]]:
    """Delete a complaint (by a person or automatically). A TAFE complaint's notifications are marked 'deleted on
    purpose' so the sync does not make it again. Returns the stored files to remove AFTER the database commit."""
    files = [(m.stored_filename, m.storage_backend) for m in c.media] + [(p.stored_filename, p.storage_backend) for p in c.photos]
    if c.source == TAFE and c.tafe_notifications:
        for n in c.tafe_notifications if c.group_key else [c.tafe_notification]:
            if n is not None:
                n.detail = jdump({**jload(n.detail, {}), "_dismissed": True})
    db.delete(c)
    return files
