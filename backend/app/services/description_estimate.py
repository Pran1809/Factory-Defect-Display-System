"""When TAFE Channel gives no defect text for a notification, the AI writes a PROBABLE defect description from:
  * the part's earlier complaints (imported register + every TAFE notification) and their categories,
  * TAFE's rejection type for this notification (e.g. Assembly Rejection - Line (A1)) and the part name,
  * the process steps of the part (PFD / Control Plan, or the generic documents marked '*').
It starts with "Probable defect:" so nobody mistakes it for TAFE's words. Hindi and Tamil are written at once.
When TAFE's real text arrives in a later sync it replaces the estimate (unless a person edited the field)."""
import json
import logging
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Complaint, HistoryComplaint, TafeNotification
from ..db import utcnow
from .ai_assist import NUMBER, parse_json_reply, two_lines
from .lifecycle import record_event
from .reference import CATEGORIES, notification_type_label
from .process_docs import documents_for
from .tafe_complaints import (DESC_VERSION, PENDING_DESC, defect_text, jdump, jload, locked, part_notifications,
                              part_vals, pkey, save_part_vals, tafe_parts)
from .translator import TranslationError, ai_status, create_message, reply_text

log = logging.getLogger("estimate")
PREFIX = "Probable defect:"

SYSTEM = f"""You are a supplier quality engineer at a maker of hydraulic pipes, tubes and brazed / welded pipe
assemblies for TAFE tractors. TAFE rejected or returned one of our parts but its defect text is not available. The
text is shown on a TV on our shop floor so workers understand what is (most likely) wrong with the part and why it
was rejected. It must fit in 2 lines on the TV.

Write:
1. "description": ONE short sentence naming the most likely defect and where it is on the part (joint, flange, nut,
   bend, thread, pipe end, surface, ...). Do not start with "Probable" (it is added for you). Max 16 words.
2. "impact": at most ONE very short sentence (max 10 words) saying why this is a problem for TAFE, for example
   "Oil leaks on the tractor." or "The pipe cannot be fitted on the line." Give "" if nothing clear follows.

Rules:
- Base it on what this part (or very similar parts) failed with before, weighted by how often and how recently,
  and on where TAFE found it.
- Name the location / feature only if the history or the rejection type supports it.
- Never invent measurements, quantities or causes. No numbers.
- Never write about the history, missing records, process documents or how sure you are in description or impact:
  talk only about the part. Put what the guess is based on in "reason" (shown only to engineers).
- Simple English. No quotation marks, no bullet points.
- category: one of {json.dumps(CATEGORIES)}.
- confidence: "high" if most earlier complaints on this part are the same defect, "medium" if there is a clear
  leader, "low" if there is little or mixed history.

Answer with JSON only: {{"description": "...", "impact": "...", "category": "...",
"confidence": "low|medium|high", "reason": "one short line: what in the history this is based on"}}"""


def _part_needs_upgrade(c: Complaint, part) -> bool:
    vals = part_vals(c, part)
    return (bool(vals.get("_desc_estimated")) and vals.get("_desc_v", 1) < DESC_VERSION
            and not vals.get("part.description") and pkey(c, part, "part.description") not in locked(c))


def _part_needs_estimate(c: Complaint, part) -> bool:
    vals = part_vals(c, part)
    if vals.get("_estimate_tried") or pkey(c, part, "part.description") in locked(c):
        return False
    return (part.description or "").startswith("[Waiting")


def needs_upgrade(c: Complaint) -> bool:
    """An estimate written by the older, one-sentence prompt (TAFE text still missing, nobody edited it)."""
    return any(_part_needs_upgrade(c, p) for p in tafe_parts(c))


def needs_estimate(c: Complaint) -> bool:
    return any(_part_needs_estimate(c, p) for p in tafe_parts(c))


def history_for(db: Session, part_number: str | None, own_no: str | None, limit: int = 15) -> list[dict]:
    if not part_number:
        return []
    out, seen = [], set()
    for h in db.execute(select(HistoryComplaint).where(HistoryComplaint.part_number == part_number)
                        .order_by(HistoryComplaint.complaint_date.desc())).scalars():
        if h.nonconformance and h.notification_no != own_no:
            out.append({"date": str(h.complaint_date or ""), "defect": h.nonconformance, "category": h.category})
            if h.notification_no:
                seen.add(h.notification_no)
    for n in db.execute(select(TafeNotification).where(TafeNotification.part_number == part_number)).scalars():
        t = defect_text(n)
        if t and n.notification_no not in seen and n.notification_no != own_no:
            out.append({"date": str(n.notification_date or ""), "defect": t, "category": None})
    out.sort(key=lambda r: r["date"], reverse=True)
    return out[:limit]


def similar_by_name(db: Session, part_name: str | None, part_number: str | None, limit: int = 8) -> list[dict]:
    """Other parts with the same name (e.g. 'ASSY. PIPE'), when the part itself has no history."""
    name = re.sub(r"[^A-Z]", "", (part_name or "").upper())
    if len(name) < 4:
        return []
    rows = []
    for h in db.execute(select(HistoryComplaint).where(HistoryComplaint.nonconformance.is_not(None))
                        .order_by(HistoryComplaint.complaint_date.desc()).limit(3000)).scalars():
        if h.part_number != part_number and re.sub(r"[^A-Z]", "", (h.part_desc or "").upper()) == name:
            rows.append({"part_number": h.part_number, "defect": h.nonconformance, "category": h.category})
            if len(rows) >= limit:
                break
    return rows


def build_prompt(db: Session, c: Complaint, part=None) -> tuple[str, dict]:
    part = part if part is not None else c.parts[0]
    mine = part_notifications(c, part)
    n = mine[0] if mine else None
    hist = history_for(db, part.part_number, n.notification_no if n else c.notification_no)
    similar = [] if len(hist) >= 3 else similar_by_name(db, c.part_name, part.part_number)
    docs, generic = documents_for(db, part.part_number)
    steps = []
    for d in docs:
        if d.doc_type == "pfd":
            steps += [f"op {r.get('op')}: {r.get('operation', '')}" for r in jload(d.rows, [])][:25]
    cats = Counter(h["category"] for h in hist if h["category"])
    L = [f"Part: {part.part_number or '?'} {c.part_name or ''}".strip(),
         f"TAFE rejection type: {notification_type_label(c.notification_type) or '-'}"
         + (f" / {n.rejection_type}" if n and n.rejection_type else ""),
         f"Rejected quantity: {part.quantity_rejected if part.quantity_rejected is not None else '-'}", ""]
    if hist:
        L.append(f"EARLIER COMPLAINTS ON THIS PART ({len(hist)} most recent; categories: "
                 + ", ".join(f"{k} x{v}" for k, v in cats.most_common()) + ")")
        L += [f"- {h['date']}: {h['defect']}" + (f" [{h['category']}]" if h["category"] else "") for h in hist]
    else:
        L.append("EARLIER COMPLAINTS ON THIS PART: none on record.")
    if similar:
        L += ["", "SAME PART NAME, OTHER PART NUMBERS"]
        L += [f"- {s['part_number']}: {s['defect']}" + (f" [{s['category']}]" if s["category"] else "") for s in similar]
    if steps:
        L += ["", "PROCESS STEPS" + (" (generic pipe process)" if generic else "")] + [f"- {s}" for s in steps]
    L += ["", "Write the JSON now."]
    evidence = {"history": len(hist), "similar": len(similar), "process_steps": len(steps), "generic_docs": generic,
                "top_categories": [k for k, _ in cats.most_common(3)]}
    return "\n".join(L), evidence


def estimate_for_complaint(db: Session, c: Complaint, upgrade: bool = False) -> list[str]:
    """Write the probable description of every TAFE defect that has no TAFE text (and its Hindi / Tamil).
    upgrade: rewrite estimates made by the older prompt instead. Returns warnings; never raises for AI problems."""
    check = _part_needs_upgrade if upgrade else _part_needs_estimate
    warnings = []
    for part in [p for p in tafe_parts(c) if check(c, p)] or ([] if c.group_key else c.parts[:1]):
        warnings += estimate_for_part(db, c, part)
    return warnings


def estimate_for_part(db: Session, c: Complaint, part) -> list[str]:
    """Write the probable description of ONE defect (and its Hindi / Tamil)."""
    vals = part_vals(c, part)
    vals["_estimate_tried"] = True
    save_part_vals(c, part, vals)
    if not ai_status()["available"]:
        return ["no probable description: AI is not available"]
    prompt, evidence = build_prompt(db, c, part)
    try:
        data = parse_json_reply(reply_text(create_message(SYSTEM, prompt, max_tokens=600)))
    except TranslationError as e:
        return [f"no probable description: {e.message}"]
    except (ValueError, json.JSONDecodeError):
        return ["no probable description: the AI reply could not be read"]
    text = re.sub(r"\s+", " ", str(data.get("description") or "")).strip().strip('"').rstrip(".")
    text = re.sub(r"^(probable|likely)( defect)?\s*:?\s*", "", text, flags=re.I)
    if not text:
        return ["no probable description: the AI gave an empty answer"]
    warnings = []
    extra = re.sub(r"\s+", " ", str(data.get("impact") or data.get("explanation") or "")).strip().strip('"')
    allowed = set(NUMBER.findall(prompt))
    if NUMBER.findall(text) and not set(NUMBER.findall(text)) <= allowed:
        return ["no probable description: the AI used numbers that are not in the history"]
    if extra and not set(NUMBER.findall(extra)) <= allowed:
        extra = ""
    part.description = two_lines(f"{PREFIX} {text}", extra)
    if data.get("category") in CATEGORIES and pkey(c, part, "part.defect_category") not in locked(c):
        part.defect_category = data["category"]
    part.updated_at = utcnow()
    vals.update({"_desc_estimated": True, "_ai_pending": False, "_desc_v": DESC_VERSION,
                 "_estimate": {"confidence": data.get("confidence"), "reason": data.get("reason"), **evidence}})
    save_part_vals(c, part, vals)
    record_event(db, c, "description_estimated", None,
                 note=f"TAFE text not available: probable description written by AI ({data.get('confidence') or '?'} confidence)")
    db.flush()
    from .auto_translate import auto_translate
    return warnings + auto_translate(db, c, [part], None)
