"""AI help for TAFE notifications: turn TAFE's short defect text into one clear English sentence and pick a
defect category. The TAFE original is always kept; if the AI changes a number or part number, its text is refused."""
import json
import logging
import re
from dataclasses import dataclass, field

from .reference import CATEGORIES
from .translator import TranslationError, ai_status, create_message, reply_text

log = logging.getLogger("ai_assist")

TIDY_SYSTEM = f"""You are a manufacturing quality engineer at an automotive pipe and tube supplier. You receive the
short defect text that the customer (TAFE) typed into its rejection notification. Rewrite it as ONE clear, complete
English sentence for the factory TV, and choose a defect category.

Rules (strict):
- Keep the meaning exactly. Fix spelling and grammar only (for example "flanse" -> "flange", "brazzing" -> "brazing").
- Keep every number, measurement, unit, tolerance, part number, thread size and code EXACTLY as written.
- Never add a cause, a fix, a quantity or any fact that is not in the text. If something is unclear, keep the
  original words for it.
- 25 words at most. No quotation marks.
- category: exactly one of {json.dumps(CATEGORIES)}.

Answer with JSON only: {{"description": "...", "category": "..."}}"""

NUMBER = re.compile(r"\d+(?:[.,/]\d+)*")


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


def tidy_defect(original: str, part_desc: str | None = None, part_number: str | None = None,
                notification_type: str | None = None) -> TidyResult:
    """Never raises for AI problems: falls back to the TAFE text with a warning."""
    original = (original or "").strip()
    if not original:
        return TidyResult(original, None, False)
    if not ai_status()["available"]:
        return TidyResult(original, None, False, warnings=["AI is not available, so the TAFE text is used as it is."])
    user = "\n".join(x for x in (
        part_desc and f"Part name: {part_desc}", part_number and f"Part number: {part_number}",
        notification_type and f"Rejection type: {notification_type}",
        "Defect text from TAFE:", "<<<", original, ">>>") if x)
    try:
        resp = create_message(TIDY_SYSTEM, user, max_tokens=400)
        data = parse_json_reply(reply_text(resp))
    except TranslationError as e:
        return TidyResult(original, None, False, warnings=[f"AI could not tidy the text: {e.message}"])
    except (ValueError, json.JSONDecodeError):
        return TidyResult(original, None, False, warnings=["AI reply could not be read, so the TAFE text is used."])
    desc = re.sub(r"\s+", " ", str(data.get("description") or "")).strip().strip('"')
    cat = data.get("category") if data.get("category") in CATEGORIES else None
    warnings = []
    lost = [n for n in NUMBER.findall(original) if n not in desc]
    ids = [w for w in re.findall(r"\b[0-9A-Z]{6,}\b", original) if any(ch.isdigit() for ch in w)]
    lost += [w for w in ids if w not in desc and w not in lost]
    if not desc or lost:
        warnings.append("AI changed or dropped " + (", ".join(lost[:4]) if lost else "the text")
                        + ", so the TAFE text is used as it is.")
        return TidyResult(original, cat, False, getattr(resp, "model", None), warnings)
    return TidyResult(desc, cat, True, getattr(resp, "model", None), warnings)
