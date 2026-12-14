"""Phase 3: AI root-cause drafts (RAG = look up the facts first, then let Claude reason from them).

For one defective part the server LOOKS UP:
  1. the part's PFD and Control Plan rows (or generic process documents marked '*'),
  2. similar past TAFE notifications whose root cause / CAPA / 5-why your team already entered on TAFE Channel,
  3. the part's earlier complaints from the imported register.
Claude then drafts occurrence / escape / system root causes and CAPA in TAFE's TIPS format, citing only what it was
given. The draft is a SUGGESTION: a quality engineer edits and accepts it. Nothing is ever sent to TAFE.
"""
import json
import re
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Complaint, DefectivePart, HistoryComplaint, ProcessDocument, TafeNotification
from .ai_assist import parse_json_reply
from .tafe_complaints import defect_text, jload
from .translator import TranslationError, create_message, reply_text

MAX_DOC_ROWS = 90
STOP = set("the a an of and or in on at to for with is was are be by observed found noticed issue problem part parts "
           "pipe assy assembly side area due not".split())

FIELDS = ["occurrence_root_cause", "escape_root_cause", "system_root_cause", "process_steps", "five_why",
          "containment", "corrective_actions", "preventive_actions", "verification", "confidence",
          "confidence_reason", "missing_information", "references"]

SYSTEM = """You are a senior supplier quality engineer at Sri Durga Engg. Works, a maker of hydraulic pipes, tubes and
brazed / welded pipe assemblies for TAFE tractors. TAFE raised a rejection notification. Draft the root-cause analysis
your team will review and then type into TAFE's TIPS form (Occurrence root cause, Escape root cause, System root
cause, CAPA).

Use ONLY the evidence given: the part's PFD and Control Plan rows, similar past cases with their root causes, and the
complaint history. Rules:
- Point to the process step(s) where the defect most likely occurs, by their op number and name from the PFD /
  Control Plan, and say which Control Plan check should have caught it and why it may not have (escape).
- Quote specifications, frequencies and sample sizes exactly as written in the Control Plan. Never invent numbers.
- These are HYPOTHESES to verify on the shop floor: say "Possible" / "Likely" and list what to check to confirm.
- If there is no PFD / Control Plan for the part, say so in missing_information and keep the suggestions general.
- Prefer causes that match how the same defect was solved before (past cases), and say when a defect is repeating.
- Simple, short English sentences a shop-floor team understands.

Answer with JSON only:
{"occurrence_root_cause": "...", "escape_root_cause": "...", "system_root_cause": "...",
 "process_steps": [{"op": "80", "operation": "...", "why": "...", "control_plan_check": "..."}],
 "five_why": ["Why 1 ...", "Why 2 ..."],
 "containment": ["..."], "corrective_actions": ["..."], "preventive_actions": ["..."],
 "verification": "how to confirm the cause and that the action worked",
 "confidence": "low | medium | high", "confidence_reason": "...",
 "missing_information": ["..."], "references": ["PFD op 80", "Control Plan op 120", "TAFE 6000xxxxxx"]}"""


def words(text: str | None) -> set:
    return {w for w in re.findall(r"[a-z]{3,}", (text or "").lower()) if w not in STOP}


def similarity(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def documents_for(db: Session, part_number: str | None) -> tuple[list[ProcessDocument], bool]:
    docs = db.execute(select(ProcessDocument)).scalars().all()
    pn = (part_number or "").strip().upper()
    mine = [d for d in docs if pn and pn in {x.strip().upper() for x in d.applies_to.split(",")}]
    if mine:
        return mine, False
    return [d for d in docs if d.applies_to.strip() == "*"], True


def _cause_of(n: TafeNotification) -> dict:
    d = jload(n.detail, {})
    f = d.get("fields", {})
    out = {k: f[k] for k in ("root_cause", "escape_root_cause", "system_root_cause", "capa") if f.get(k)}
    tables = d.get("tables", {})
    if tables.get("five_why"):
        out["five_why"] = [" / ".join(r) for r in tables["five_why"]["rows"]][:5]
    if tables.get("action_plan"):
        out["actions"] = [" / ".join(r[:2]) for r in tables["action_plan"]["rows"]][:5]
    return out


def gather(db: Session, c: Complaint, part: DefectivePart) -> dict:
    text = part.description or ""
    mine = words(text) | words(part.defect_category)
    pn = part.part_number
    docs, generic = documents_for(db, pn)
    doc_rows = []
    for d in docs:
        for r in jload(d.rows, [])[:MAX_DOC_ROWS]:
            doc_rows.append({"doc": "PFD" if d.doc_type == "pfd" else "Control Plan", "doc_id": d.id, "text": r.get("text", "")})

    cases = []
    for n in db.execute(select(TafeNotification).where(TafeNotification.detail.is_not(None))).scalars():
        if n.notification_no == c.notification_no:
            continue
        cause = _cause_of(n)
        if not cause:
            continue
        sim = similarity(mine, words(defect_text(n)))
        score = sim * 5 + (3 if pn and n.part_number == pn else 0)
        if score > 0.4:
            cases.append((score, n, cause))
    cases.sort(key=lambda x: -x[0])

    hist = []
    if pn:
        hist = db.execute(select(HistoryComplaint).where(HistoryComplaint.part_number == pn)
                          .order_by(HistoryComplaint.complaint_date.desc()).limit(12)).scalars().all()
    similar_hist = []
    for h in db.execute(select(HistoryComplaint).where(HistoryComplaint.nonconformance.is_not(None))).scalars():
        if h.part_number == pn:
            continue
        sim = similarity(mine, words(h.nonconformance))
        if sim >= 0.3:
            similar_hist.append((sim, h))
    similar_hist.sort(key=lambda x: -x[0])

    year_ago = date.today() - timedelta(days=365)
    tafe_same = db.execute(select(TafeNotification).where(TafeNotification.part_number == pn)).scalars().all() if pn else []
    dates = [h.complaint_date for h in hist if h.complaint_date] + [n.notification_date for n in tafe_same if n.notification_date]
    return {
        "generic_docs": generic, "docs": [{"id": d.id, "title": d.title, "type": d.doc_type} for d in docs],
        "doc_rows": doc_rows,
        "cases": [{"notification_no": n.notification_no, "part_number": n.part_number, "date": str(n.notification_date or ""),
                   "defect": defect_text(n), **cause} for _, n, cause in cases[:6]],
        "part_history": [{"date": str(h.complaint_date or ""), "defect": h.nonconformance, "category": h.category,
                          "qty": h.qty} for h in hist],
        "similar_history": [{"part_number": h.part_number, "defect": h.nonconformance, "category": h.category}
                            for _, h in similar_hist[:6]],
        "repeat": {"total": len(set(dates)), "last_12_months": sum(1 for d in dates if d >= year_ago),
                   "categories": Counter(h.category for h in hist if h.category).most_common(3)},
    }


def build_prompt(c: Complaint, part: DefectivePart, ev: dict) -> str:
    L = ["NEW COMPLAINT",
         f"Part: {part.part_number or '?'} {c.part_name or ''}".strip(),
         f"Plant: {c.plant or '?'}   Notification: {c.notification_no or c.complaint_code}   Type: {c.notification_type or '-'}",
         f"Defect: {part.description}", f"Category: {part.defect_category or '-'}   Rejected qty: {part.quantity_rejected if part.quantity_rejected is not None else '-'}"]
    tafe = jload(c.tafe_values, {})
    if tafe.get("part.description") and tafe["part.description"] != part.description:
        L.append(f"Defect as typed by TAFE: {tafe['part.description']}")
    r = ev["repeat"]
    L += ["", f"REPEAT CHECK: this part had {r['total']} complaint(s) on record, {r['last_12_months']} in the last 12 months."]
    if ev["doc_rows"]:
        L += ["", "PROCESS DOCUMENTS" + (" (GENERIC - not specific to this part)" if ev["generic_docs"] else " (for this part)")]
        L += [f"- [{x['doc']}] {x['text']}" for x in ev["doc_rows"]]
    else:
        L += ["", "PROCESS DOCUMENTS: none uploaded for this part."]
    if ev["cases"]:
        L += ["", "SIMILAR PAST CASES WITH THE ROOT CAUSE YOUR TEAM GAVE TAFE"]
        for k in ev["cases"]:
            L.append(f"- TAFE {k['notification_no']} part {k['part_number']} ({k['date']}): defect: {k['defect']}")
            for key in ("root_cause", "escape_root_cause", "system_root_cause", "capa"):
                if k.get(key):
                    L.append(f"    {key}: {k[key]}")
            for w in k.get("five_why", []):
                L.append(f"    why: {w}")
    if ev["part_history"]:
        L += ["", "EARLIER COMPLAINTS ON THIS PART (register)"]
        L += [f"- {h['date']}: {h['defect']} [{h['category'] or '-'}] qty {h['qty'] or '-'}" for h in ev["part_history"]]
    if ev["similar_history"]:
        L += ["", "SIMILAR DEFECTS ON OTHER PARTS (register)"]
        L += [f"- {h['part_number']}: {h['defect']} [{h['category'] or '-'}]" for h in ev["similar_history"]]
    L += ["", "Write the JSON now."]
    return "\n".join(L)


def generate(db: Session, c: Complaint, part: DefectivePart) -> tuple[dict, dict, str]:
    """(content, evidence summary, model). Raises TranslationError for AI problems, ValueError for a bad reply."""
    ev = gather(db, c, part)
    resp = create_message(SYSTEM, build_prompt(c, part, ev), max_tokens=3000, timeout=150)
    try:
        data = parse_json_reply(reply_text(resp))
    except (ValueError, json.JSONDecodeError) as e:
        raise ValueError("The AI reply could not be read. Please try again.") from e
    content = {k: data.get(k) for k in FIELDS}
    summary = {"generic_docs": ev["generic_docs"], "docs": ev["docs"], "doc_rows": len(ev["doc_rows"]),
               "cases": [k["notification_no"] for k in ev["cases"]], "part_history": len(ev["part_history"]),
               "similar_history": len(ev["similar_history"]), "repeat": ev["repeat"]}
    return content, summary, getattr(resp, "model", "") or ""


__all__ = ["generate", "gather", "build_prompt", "documents_for", "TranslationError", "FIELDS"]
