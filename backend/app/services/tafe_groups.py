"""Weekly sync: TAFE notifications become ONE multi-defect complaint per part number.

Rules (owner decisions, 18/12/2026):
  * All notifications of one part number go into one complaint of type "multiple" (never single-part).
  * Notifications about the SAME issue are cumulated into one defect: how many times it was reported, the total
    rejected quantity, and every notification number. AI decides what counts as the same issue (similar wording
    when AI is off or fails).
  * At most TAFE_ISSUES_PER_COMPLAINT (3) defects per complaint; a 4th issue starts a second complaint for the
    same part number.
  * A later week's reports of the part are added to its complaint while that is still active (not archived, not
    expired) and has room. Only counts and quantities changing keeps a published complaint on the TV; a NEW issue
    takes it off the TV until a person checks the new text and publishes it again.
  * Re-reading the same notifications never changes anything: each notification is counted once (its link to the
    defect is stored), and a notification TAFE did not change is recognised by its fingerprint.
Complaints made per notification before this version are not regrouped; they keep their old behaviour.
"""
import hashlib
import json
import logging
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..db import utcnow
from ..models import ARCHIVED, DRAFT, MULTIPLE, PUBLISHED, TAFE, UNPUBLISHED, Complaint, DefectivePart, TafeNotification
from .lifecycle import change_status, next_complaint_code, record_event, revoke_approval_if_changed, upgrade_legacy_hashes
from .reference import plant_label
from .tafe.jsf import clean_lot
from .tafe_complaints import (LABELS, PENDING_DESC, conflicts, defect_text, jdump, jload, label_of, locked, pkey)

log = logging.getLogger("tafe_groups")

COMPLAINT_KEYS = ("plant", "inspection_date", "part_name", "batch_number")
PART_KEYS = ("part.part_number", "part.description", "part.quantity_rejected")


def group_key(part_number: str | None) -> str:
    return re.sub(r"\s+", "", (part_number or "")).upper()[:100]


def fingerprint(n: TafeNotification) -> str:
    """Everything of a notification the complaint uses: when it is the same, re-reading it changes nothing."""
    data = [n.part_number, n.part_desc, n.plant, n.qty, n.lot_no, n.status, n.notification_type, n.tips_level,
            n.notification_date.isoformat() if n.notification_date else None, n.rejection_type, defect_text(n)]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- expiry

def expiry_of(c: Complaint):
    """When a published TAFE complaint leaves the TV (None: never). Complaints published before this version have
    no stored time: theirs is counted from their publishing."""
    days = get_settings().tafe_expiry_days
    if c.source != TAFE or not days:
        return None
    if c.expires_at:
        return c.expires_at
    return c.published_at + timedelta(days=days) if c.published_at else None


def is_expired(c: Complaint, now=None) -> bool:
    at = expiry_of(c)
    return at is not None and c.status_code == PUBLISHED and at <= (now or utcnow())


def restart_expiry(c: Complaint, now=None) -> None:
    days = get_settings().tafe_expiry_days
    c.expires_at = (now or utcnow()) + timedelta(days=days) if (days and c.source == TAFE) else None


def archive_expired(db: Session, note=None) -> int:
    """Archive every published TAFE complaint whose time on the TV is over. They can be restored from the archive."""
    if not get_settings().tafe_expiry_days:
        return 0
    now = utcnow()
    rows = db.execute(select(Complaint).where(Complaint.source == TAFE, Complaint.status_code == PUBLISHED)).scalars().all()
    n = 0
    for c in rows:
        if is_expired(c, now):
            change_status(db, c, ARCHIVED, None, "expired",
                          f"Removed from the TV automatically: {get_settings().tafe_expiry_days} days after publishing")
            n += 1
    if n and note:
        note(f"expiry: {n} TAFE complaint(s) older than {get_settings().tafe_expiry_days} days archived (restorable)")
    return n


# ---------------------------------------------------------------- drafts nobody published

IST_OFFSET = timedelta(hours=5, minutes=30)


def last_change(c: Complaint):
    return c.updated_at or c.created_at


def archive_after(c: Complaint):
    """The India-time DATE from which a never-published TAFE complaint is ARCHIVED (at the next sync on or after it);
    None when the rule does not apply to it."""
    days = get_settings().tafe_draft_days
    if not days or c.source != TAFE or c.status_code not in (DRAFT, UNPUBLISHED) or not last_change(c):
        return None
    return (last_change(c) + IST_OFFSET).date() + timedelta(days=days)


AUTO_ARCHIVED = "auto_archived"   # history action of a draft archived by this rule (the TV expiry uses "expired")


def archive_stale_drafts(db: Session, note=None, today=None) -> list[str]:
    """ARCHIVE TAFE complaints that nobody published within TAFE_DRAFT_DAYS of their last change (new TAFE report or
    a person's edit): drafts, and complaints taken off the TV and not published again. Nothing is deleted: the
    complaint, its history, its photos and videos and its links to the TAFE notifications all stay, and it can be
    restored (Sync page, or the complaint's Restore button). Complaints typed in by hand are never touched.
    Counted in whole India-time days, so last Sunday's drafts go at this Sunday's sync."""
    if not get_settings().tafe_draft_days:
        return []
    today = today or (utcnow() + IST_OFFSET).date()
    rows = db.execute(select(Complaint).where(Complaint.source == TAFE, Complaint.status_code.in_([DRAFT, UNPUBLISHED]))).scalars().all()
    archived = []
    for c in rows:
        due = archive_after(c)
        if due is not None and due <= today:
            change_status(db, c, ARCHIVED, None, AUTO_ARCHIVED,
                          f"Archived automatically: not published within {get_settings().tafe_draft_days} days of its "
                          "last change. Nothing was deleted; restore it to work on it again.")
            archived.append(c.complaint_code)
            log.info("complaint %s archived automatically: not published within %s days of its last change",
                     c.complaint_code, get_settings().tafe_draft_days)
    if archived:
        db.commit()
        if note:
            note(f"{len(archived)} TAFE complaint(s) not published within {get_settings().tafe_draft_days} days "
                 "archived (nothing deleted; restorable from this page): "
                 + ", ".join(archived[:20]) + (" ..." if len(archived) > 20 else ""))
    return archived


# ---------------------------------------------------------------- same issue?

WORD = re.compile(r"[a-z0-9]*[a-z][a-z0-9]*")   # words and codes like "m5" (bare numbers such as 11.8 are ignored)
STOP = {"the", "a", "an", "of", "in", "on", "at", "and", "or", "is", "was", "are", "to", "for", "with", "not", "found",
        "observed", "part", "parts", "pc", "pcs", "nos", "no", "qty", "due", "from", "by", "as", "this", "that", "be"}


def _words(text: str) -> set:
    return {w for w in WORD.findall((text or "").lower()) if w not in STOP and len(w) > 1}


def similar(a: str, b: str) -> bool:
    """Same issue by wording (used when AI is not available): identical words, or most of them shared."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return not wa and not wb          # two reports without text are one "description not given" issue
    if wa == wb:
        return True
    codes_a, codes_b = {w for w in wa if any(ch.isdigit() for ch in w)}, {w for w in wb if any(ch.isdigit() for ch in w)}
    if codes_a and codes_b and codes_a != codes_b:
        return False                      # e.g. thread M5 vs M6: the same words about a different feature
    return len(wa & wb) / len(wa | wb) >= 0.5


def match_by_wording(existing: list[tuple[int, str]], new: list[tuple[str, str]]) -> dict[str, str]:
    """notification no -> "E<part id>" (an existing issue) or "N<k>" (k-th new issue)."""
    out, groups = {}, []   # groups: (label, text)
    for no, text in new:
        hit = next((f"E{pid}" for pid, t in existing if similar(t, text)), None)
        if hit is None:
            hit = next((lab for lab, t in groups if similar(t, text)), None)
        if hit is None:
            hit = f"N{len(groups) + 1}"
            groups.append((hit, text))
        out[no] = hit
    return out


AI_SYSTEM = """You group quality complaints. A customer (TAFE) reported problems with ONE part number of a supplier.
Decide which reports describe the SAME issue (same defect type at the same place on the part, even if worded
differently, e.g. "weld leak" and "leak at welding joint"). Different defects, or the same defect at a clearly
different place, are different issues. A report without text matches only another report without text.
Answer with JSON only: {"R1": "E2", "R2": "N1", ...} giving, for EVERY report, either the existing issue it
belongs to (E...) or a new issue label (N1, N2, ...; reports of the same new issue share one label)."""


def match_with_ai(part_number: str, part_name: str | None, existing: list[tuple[int, str]],
                  new: list[tuple[str, str]]) -> dict[str, str] | None:
    """Like match_by_wording, decided by Claude. None when AI is not available or its answer is unusable."""
    from .ai_assist import parse_json_reply
    from .translator import TranslationError, ai_status, create_message, reply_text
    s = get_settings()
    if not (s.tafe_group_with_ai and s.tafe_auto_ai) or not ai_status()["available"]:
        return None                    # AI off for the sync (TAFE_AUTO_AI) or for grouping: wording decides
    lines = [f"Part number: {part_number}" + (f" ({part_name})" if part_name else ""), "", "EXISTING ISSUES"]
    lines += [f"E{pid}: {t or '(no text)'}" for pid, t in existing] or ["(none)"]
    lines += ["", "NEW REPORTS"] + [f"R{i}: {t or '(no text)'}" for i, (_, t) in enumerate(new, 1)]
    try:
        data = parse_json_reply(reply_text(create_message(AI_SYSTEM, "\n".join(lines), max_tokens=400)))
    except (TranslationError, ValueError, json.JSONDecodeError) as e:
        log.info("AI grouping not used for %s: %s", part_number, e)
        return None
    valid_e = {f"E{pid}" for pid, _ in existing}
    out = {}
    for i, (no, _) in enumerate(new, 1):
        v = str(data.get(f"R{i}", "")).strip().upper()
        if v not in valid_e and not re.fullmatch(r"N\d{1,2}", v):
            return None                     # one answer missing or invented: do not trust the reply
        out[no] = v
    return out


def match_issues(part_number, part_name, existing, new) -> tuple[dict[str, str], bool]:
    """(notification no -> issue label, decided by AI?)."""
    if len(new) == 1 and not existing:
        return {new[0][0]: "N1"}, False
    got = match_with_ai(part_number, part_name, existing, new)
    if got is not None:
        return got, True
    return match_by_wording(existing, new), False


# ---------------------------------------------------------------- complaints of one part number

def active_complaints(db: Session, key: str, now=None) -> list[Complaint]:
    """The part number's grouped complaints that new reports may still join (oldest first)."""
    rows = db.execute(select(Complaint).where(Complaint.group_key == key, Complaint.source == TAFE,
                                              Complaint.status_code != ARCHIVED)
                      .options(selectinload(Complaint.parts)).order_by(Complaint.id)).scalars().all()
    return [c for c in rows if not is_expired(c, now)]


def issue_text(part: DefectivePart) -> str:
    """TAFE's own words for a defect (what new reports are compared with)."""
    return jload(part.tafe_values, {}).get("part.description") or ""


def _new_complaint(db: Session, key: str, lead: TafeNotification) -> Complaint:
    c = Complaint(source=TAFE, complaint_type=MULTIPLE, status_code=DRAFT, group_key=key,
                  complaint_code=next_complaint_code(db, utcnow().year), part_name=lead.part_desc or None)
    c.tafe_values = jdump({})
    c.parts = []
    db.add(c)
    db.flush()
    record_event(db, c, "created_from_tafe", None, None, DRAFT,
                 note=f"Created automatically from TAFE Channel (part number {lead.part_number}): "
                      "one complaint for the part, repeated reports counted together")
    return c


def place(db: Session, key: str, notes: list[TafeNotification], stats: dict) -> tuple[list[Complaint], set[int]]:
    """Put NEW notifications (not yet in any complaint) of one part number into complaints. Returns the complaints
    touched (their totals are then recomputed by refresh) and the ids of those created now."""
    s = get_settings()
    cap = s.tafe_issues_per_complaint
    targets = active_complaints(db, key)
    existing = [(p.id, issue_text(p)) for c in targets for p in c.parts if p.tafe_values]
    new = [(n.notification_no, defect_text(n)) for n in notes]
    by_no = {n.notification_no: n for n in notes}
    labels, by_ai = match_issues(notes[0].part_number, notes[0].part_desc, existing, new)
    stats["grouped_by_ai" if by_ai else "grouped_by_wording"] = stats.get("grouped_by_ai" if by_ai else "grouped_by_wording", 0) + 1
    parts = {p.id: (c, p) for c in targets for p in c.parts}
    touched: dict[int, Complaint] = {}
    fresh: set[int] = set()
    new_parts: set[int] = set()
    new_groups: dict[str, list[TafeNotification]] = {}
    for no, lab in labels.items():
        n = by_no[no]
        if lab.startswith("E") and int(lab[1:]) in parts:
            c, p = parts[int(lab[1:])]
            n.complaint_id, n.part_id = c.id, p.id
            touched[c.id] = c
            stats["repeats_merged"] = stats.get("repeats_merged", 0) + 1
        else:
            new_groups.setdefault(lab, []).append(n)
    # biggest new issues first, so the first complaint shows the most important ones
    ordered = sorted(new_groups.values(), key=lambda g: (-len(g), -sum(x.qty or 0 for x in g), g[0].notification_no))
    for group in ordered:
        lead = min(group, key=lambda x: (x.notification_date or date.max, x.notification_no))
        home = next((c for c in targets if len(c.parts) < cap), None)
        if home is None:
            home = _new_complaint(db, key, lead)
            targets.append(home)
            fresh.add(home.id)
            stats["complaints_new"] = stats.get("complaints_new", 0) + 1
        elif home.status_code == PUBLISHED:
            change_status(db, home, UNPUBLISHED, None, "auto_unpublished",
                          "Removed from the TV: TAFE reported a NEW issue for this part. Check the new defect "
                          "and publish again.")
            stats["taken_off_tv"] = stats.get("taken_off_tv", 0) + 1
        text = defect_text(lead)
        part = DefectivePart(sort_order=max((p.sort_order for p in home.parts), default=-1) + 1,
                             part_number=lead.part_number, description=text or PENDING_DESC)
        part.tafe_values = jdump({"_lead": lead.notification_no, "_ai_pending": bool(text)})
        home.parts.append(part)
        db.flush()
        new_parts.add(part.id)
        for n in group:
            n.complaint_id, n.part_id = home.id, part.id
        if home.id not in fresh:
            record_event(db, home, "tafe_issue_added", None,
                         note=f"New issue from TAFE added as defect {len(home.parts)}")
        touched[home.id] = home
        stats["issues_added"] = stats.get("issues_added", 0) + 1
        stats["repeats_merged"] = stats.get("repeats_merged", 0) + len(group) - 1
    db.flush()
    stats.setdefault("_made_parts", []).extend(sorted(new_parts))
    stats.setdefault("_made_complaints", []).extend(sorted(fresh))
    return list(touched.values()), fresh


def _apply(c: Complaint, part: DefectivePart | None, prev: dict, vals: dict, lock: set, conf: dict) -> list[str]:
    """Write TAFE's new values that changed, except locked fields (those become conflicts). Returns changed keys."""
    from .tafe_complaints import _get, _set
    changed = []
    for k, v in vals.items():
        if prev.get(k) == v:
            continue
        lk = pkey(c, part, k) if part is not None else k
        if lk in lock:
            if _get(c, part, k) != v:
                conf[lk] = {"tafe": v, "previous_tafe": prev.get(k)}
        else:
            _set(c, part, k, v)
            changed.append(lk)
        prev[k] = v
    return changed


def refresh(db: Session, c: Complaint, quiet: bool = False) -> list[str]:
    """Recompute a grouped complaint from the notifications counted in it: per defect the total rejected quantity,
    how often it was reported and TAFE's text; for the complaint the plants, latest date, part name and lots.
    Fields a person edited are kept (TAFE's new value becomes a conflict). Returns the changed field keys.
    quiet: the complaint was made in this same step (its creation is already in the history)."""
    notes = db.execute(select(TafeNotification).where(TafeNotification.complaint_id == c.id)
                       .order_by(TafeNotification.notification_date, TafeNotification.id)).scalars().all()
    if not notes:
        return []
    lock, conf = locked(c), conflicts(c)
    upgrade_legacy_hashes(c)
    changed: list[str] = []
    plants = []
    for n in notes:
        label = plant_label(n.plant)
        if label and label not in plants:
            plants.append(label)
    lots = []
    for n in notes:
        lot = clean_lot(n.lot_no)
        if lot and lot not in lots:
            lots.append(lot)
    dates = [n.notification_date for n in notes if n.notification_date]
    latest = max(notes, key=lambda n: (n.notification_date or date.min, n.id))
    cvals = {"plant": ", ".join(plants)[:100] or None,
             "inspection_date": max(dates).isoformat() if dates else None,
             "part_name": next((n.part_desc for n in reversed(notes) if n.part_desc), None),
             "batch_number": ", ".join(lots)[:100] or None}
    prev = jload(c.tafe_values, {})
    changed += _apply(c, None, prev, cvals, lock, conf)
    c.tafe_values = jdump(prev)
    for part in c.parts:
        mine = [n for n in notes if n.part_id == part.id]
        if not part.tafe_values or not mine:
            continue
        pv = jload(part.tafe_values, {})
        lead = next((n for n in mine if n.notification_no == pv.get("_lead")), mine[0])
        qty = [n.qty for n in mine if n.qty is not None]
        pvals = {"part.part_number": lead.part_number or None, "part.description": defect_text(lead) or None,
                 "part.quantity_rejected": sum(qty) if qty else None}
        before = {k: pv.get(k) for k in PART_KEYS}
        got = _apply(c, part, pv, pvals, lock, conf)
        if pkey(c, part, "part.description") in got or (before["part.description"] != pvals["part.description"]
                                                         and pkey(c, part, "part.description") not in lock):
            pv["_ai_pending"] = bool(pvals["part.description"])
            if pvals["part.description"]:
                pv.pop("_desc_estimated", None)
        pv["_lead"] = lead.notification_no
        pv["_notifications"] = [n.notification_no for n in mine]
        pv["_seen"] = {n.notification_no: fingerprint(n) for n in mine}
        part.tafe_values = jdump(pv)
        if part.occurrences != len(mine):
            part.occurrences = len(mine)
            changed.append(f"part.occurrences@{part.id}")
        changed += got
    c.tafe_conflicts = jdump(conf) if conf else None
    c.notification_type, c.tips_level, c.tafe_status = latest.notification_type, latest.tips_level, latest.status
    c.tafe_synced_at = utcnow()
    real = [k for k in changed if not k.startswith("part.occurrences")]
    if real:
        revoke_approval_if_changed(db, c, None)
    if changed and not quiet:
        record_event(db, c, "tafe_updated", None,
                     note=("Updated from TAFE Channel: " + ", ".join(sorted({label_of(c, k) if not k.startswith("part.occurrences")
                                                                           else "times reported" for k in changed})))[:500])
    if changed:
        c.updated_at = utcnow()
    if c.status_code == PUBLISHED and any(k.startswith("part.occurrences") for k in changed):
        restart_expiry(c)              # reported again: it stays on the TV for another full period
    return changed


def is_unchanged(c: Complaint, n: TafeNotification) -> bool:
    """A notification already counted in this grouped complaint that TAFE did not change since."""
    if n.part_id is None:
        return True                    # its defect was removed by a person: nothing to do for it
    part = next((p for p in c.parts if p.id == n.part_id), None)
    if part is None or not part.tafe_values:
        return True
    return jload(part.tafe_values, {}).get("_seen", {}).get(n.notification_no) == fingerprint(n)


LABELS.setdefault("part.occurrences", "Times reported")


def grouping_totals(db: Session, outcomes: dict, made_complaints, made_parts) -> dict:
    """The run's grouping figures from its FINAL outcomes (a notification whose last outcome is not "created" - for
    example its complaint was deleted before a retry - is not counted): new complaints and new defects made by this
    run that still hold such notifications, and the repeats counted into a defect."""
    nos = [no for no, o in outcomes.items() if o == "created"]
    rows = []
    for i in range(0, len(nos), 500):
        rows += db.execute(select(TafeNotification.complaint_id, TafeNotification.part_id).where(
            TafeNotification.notification_no.in_(nos[i:i + 500]), TafeNotification.part_id.is_not(None))).all()
    made_c, made_p = set(made_complaints or []), set(made_parts or [])
    new_c = len({c for c, _ in rows} & made_c)
    new_p = len({p for _, p in rows} & made_p)
    return {"complaints_new": new_c, "issues_added": new_p, "repeats_merged": max(0, len(rows) - new_p)}


# ---------------------------------------------------------------- states shown on the Sync page

STATES = ("pending", "published", "expired", "archived")


def archive_event(c: Complaint):
    """The history entry that archived the complaint (latest one), or None."""
    evs = [e for e in c.events if e.to_status == ARCHIVED]
    return max(evs, key=lambda e: (e.created_at, e.id)) if evs else None


def state_of(c: Complaint, now=None) -> str:
    """pending: draft or taken off the TV (not on the TV, waiting for a person); published: on the TV;
    expired: archived because its time on the TV was over (or past that time and about to be archived);
    archived: archived because nobody published it in time, or archived by a person."""
    if c.status_code == PUBLISHED:
        return "expired" if is_expired(c, now) else "published"
    if c.status_code == ARCHIVED:
        ev = archive_event(c)
        return "expired" if ev is not None and ev.action == "expired" else "archived"
    return "pending"
