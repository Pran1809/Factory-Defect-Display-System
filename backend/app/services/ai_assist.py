"""AI help for TAFE notifications: turn TAFE's short defect text into one clear English sentence and pick a
defect category. The TAFE original is always kept; if the AI changes a number or part number, its text is refused.
A long TAFE remark (paperwork around the defect) may be reduced to the defect itself; its measurements must stay."""
import json
import logging
import re
from dataclasses import dataclass, field

from .reference import CATEGORIES
from .translator import TranslationError, ai_status, create_message, reply_text

log = logging.getLogger("ai_assist")

TIDY_SYSTEM = f"""You are a manufacturing quality engineer at an automotive pipe and tube supplier (hydraulic pipes,
tubes, brazed and welded pipe assemblies for TAFE tractors). Our parts were rejected or returned by the customer
(TAFE). The text is shown on a TV on our shop floor so that workers understand WHAT is wrong with the part and WHY
TAFE rejected it. It must fit in 2 lines on the TV.

Write two things:
1. "defect": ONE short English sentence with exactly the meaning of TAFE's text: what is wrong and where on the
   part. Fix spelling and grammar only (for example "flanse" -> "flange", "brazzing" -> "brazing"). Keep every
   number, measurement, unit, tolerance, part number, thread size and code EXACTLY as written.
2. "impact": at most ONE very short sentence (max 12 words) saying why this is a problem for TAFE, for example
   "Oil leaks from the joint on the tractor." or "The pipe cannot be fitted on the assembly line." Use only what
   clearly follows from the defect or from where TAFE found it. If nothing clear follows, give "".

Long TAFE texts: sometimes TAFE's text is a long remark with paperwork (store / notification numbers, invoice,
LR, vehicle, transporter, supplier, document dates, quantities on the invoice). Then leave the paperwork out and
write ONLY what is wrong with the part (for example "Pipe received bare, without painting."). Measurements,
tolerances, thread sizes and units of the defect must still be kept exactly.

Rules (strict):
- defect + impact together at most 30 words. Simple English that a shop-floor worker understands.
- Never invent a cause, a fix, a measurement or any number.
- Never write about missing data, history, records, process documents or confidence. Talk only about the part.
- No quotation marks, no bullet points.
- category: exactly one of {json.dumps(CATEGORIES)}.

Answer with JSON only: {{"defect": "...", "impact": "...", "category": "..."}}"""

TV_CHARS = 180  # about 2 lines of English on the TV

# Sentences about the AI's own sources, not about the part: never shown to workers
META = re.compile(r"\b(on record|records? show|no (?:earlier|previous|past|clear)|history|historical|data|"
                  r"documents?|process steps (?:are|were)|not given|not available|no information|confidence|"
                  r"no clear pattern)\b", re.I)


def sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+", text or "") if x.strip()]


def two_lines(main: str, extra: str = "", limit: int = TV_CHARS) -> str:
    """Main sentence (always kept), then the extra sentence only if it is about the part and everything still fits
    in about 2 TV lines."""
    main = (main or "").strip()
    if main and main[-1] not in ".!?":
        main += "."
    out = main
    for sent in sentences(extra):
        if META.search(sent):
            continue
        if sent[-1] not in ".!?":
            sent += "."
        if len(out) + 1 + len(sent) > limit:
            break
        out = f"{out} {sent}".strip()
    return out


NUMBER = re.compile(r"\d+(?:[.,/]\d+)*")
# A TAFE text longer than this cannot be shown on the TV as it is: it is usually a remark full of paperwork
# (invoice, LR, vehicle, store notification numbers). Then the AI may leave those numbers out, but never the
# measurements, tolerances or thread sizes of the defect, and it may never add a number.
LONG_TEXT = 200
MEASURE = re.compile(
    r"(?:[±]\s*|\+/-\s*)?\d+(?:[.,]\d+)?\s*(?:(?:mm|cm|deg|degrees?|kgf|kg|bar|psi|nm|n-m|mpa|microns?|µm|um)\b|°|%)"
    r"|[±]\s*\d+(?:[.,]\d+)?|\+/-\s*\d+(?:[.,]\d+)?|\bm\d+(?:\s*x\s*\d+(?:[.,]\d+)?)?\b", re.I)


def must_keep(original: str) -> list[str]:
    """The numbers of a LONG TAFE text that the tidied defect must keep: measurements, tolerances, thread sizes."""
    out = []
    for m in MEASURE.finditer(original or ""):
        for n in NUMBER.findall(m.group(0)):
            if n not in out:
                out.append(n)
    return out


@dataclass
class TidyResult:
    description: str
    category: str | None
    used_ai: bool
    model: str | None = None
    warnings: list[str] = field(default_factory=list)


def parse_json_reply(text: str) -> dict:
    """The first JSON object in the reply (models sometimes wrap it in ```json fences)."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return json.loads(m.group(0))


def _numbers(text: str) -> set[str]:
    return set(NUMBER.findall(text or ""))


def tidy_defect(original: str, part_desc: str | None = None, part_number: str | None = None,
                notification_type: str | None = None, context: list[str] | None = None) -> TidyResult:
    """Never raises for AI problems: falls back to the TAFE text with a warning.

    The result is TAFE's meaning in one clean sentence plus, when it fits in 2 TV lines, why it is a problem. The defect
    sentence must keep every number of TAFE's text; the explanation may only use numbers found in the input,
    otherwise it is dropped (the defect sentence is still used)."""
    original = (original or "").strip()
    if not original:
        return TidyResult(original, None, False)
    if not ai_status()["available"]:
        return TidyResult(original, None, False, warnings=["AI is not available, so the TAFE text is used as it is."])
    facts = [x for x in (part_desc and f"Part name: {part_desc}", part_number and f"Part number: {part_number}",
                         notification_type and f"Rejection type: {notification_type}") if x] + list(context or [])
    user = "\n".join([*facts, "", "Defect text from TAFE:", "<<<", original, ">>>", "", "Write the JSON now."])
    try:
        resp = create_message(TIDY_SYSTEM, user, max_tokens=700)
        data = parse_json_reply(reply_text(resp))
    except TranslationError as e:
        return TidyResult(original, None, False, warnings=[f"AI could not tidy the text: {e.message}"])
    except (ValueError, json.JSONDecodeError):
        return TidyResult(original, None, False, warnings=["AI reply could not be read, so the TAFE text is used."])
    clean = lambda v: re.sub(r"\s+", " ", str(v or "")).strip().strip('"').strip()
    desc = clean(data.get("defect") or data.get("description"))
    extra = clean(data.get("impact") or data.get("explanation"))
    cat = data.get("category") if data.get("category") in CATEGORIES else None
    model = getattr(resp, "model", None)
    warnings = []
    # whole numbers and codes must be kept: "15" is NOT kept when the AI wrote "115"
    have = _numbers(desc)
    long_text = len(original) > LONG_TEXT
    if long_text:
        # a long remark: only the defect's measurements, tolerances and thread sizes must be kept
        lost = [n for n in must_keep(original) if n not in have]
    else:
        lost = [n for n in dict.fromkeys(NUMBER.findall(original)) if n not in have]
        words = set(re.findall(r"\b[0-9A-Za-z]+\b", desc.upper()))
        ids = [w for w in re.findall(r"\b[0-9A-Z]{6,}\b", original.upper()) if any(ch.isdigit() for ch in w)]
        lost += [w for w in ids if w not in words and w not in lost]
    new = _numbers(desc) - _numbers(original)
    if new and not lost:
        lost = [f"added {n}" for n in sorted(new)[:4]]
    if not desc or lost:
        warnings.append("AI changed or dropped " + (", ".join(lost[:4]) if lost else "the text")
                        + ", so the TAFE text is used as it is.")
        return TidyResult(original, cat, False, model, warnings)
    if long_text and len(_numbers(desc)) < len(set(NUMBER.findall(original))):
        warnings.append("TAFE's text was long: the AI kept only the defect and left out paperwork such as invoice, "
                        "vehicle and document numbers. TAFE's full text is kept below.")
    if extra:
        new = _numbers(extra) - _numbers(user)
        if new:
            warnings.append("The AI explanation used numbers that are not in TAFE's data ("
                            + ", ".join(sorted(new)[:4]) + "), so only the defect sentence is used.")
            extra = ""
    return TidyResult(two_lines(desc, extra), cat, True, model, warnings)
