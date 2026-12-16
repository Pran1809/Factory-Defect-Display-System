"""Automatic Hindi and Tamil: whenever a part's English is saved (typed by a person or read from TAFE), both
explanations are written straight away and, when they pass the checks, approved automatically.

The guard: an automatic approval happens only if the translation passed every check, i.e. it is real Hindi /
Tamil, every number and identifier of the English is still in it, and nothing was flagged. Otherwise the text is
saved as a draft and a person approves it. Anything can still be edited; an edit saved by a person is approved.
Settings: AUTO_TRANSLATE (write automatically) and AUTO_APPROVE_TRANSLATIONS (approve automatically).
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import Complaint, DefectivePart, HindiTranslation, TamilTranslation
from .lifecycle import current_for, part_label, record_event, source_hash
from .translator import TranslationError, ai_status, is_length_warning, translate_part

log = logging.getLogger("auto_translate")
NAMES = {"hi": "Hindi", "ta": "Tamil"}
# Hindi may write digits as Devanagari (०-९), Tamil as Tamil digits (௦-௯): compare them as 0-9
DIGITS = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def missing_numbers(english: str, translated: str) -> list[str]:
    have = set(NUMBER.findall((translated or "").translate(DIGITS)))
    return [n for n in dict.fromkeys(NUMBER.findall(english or "")) if n not in have]


def needs_translation(c: Complaint, part: DefectivePart, lang: str, retry_drafts: bool = False) -> bool:
    if not (part.description or "").strip() or part.description.startswith("[Waiting"):
        return False
    cur = current_for(part, lang)
    if not (cur and cur.source_hash == source_hash(c, part)):
        return True
    # an automatic draft that was not approved (for example too long under the old rules): try again
    return retry_drafts and cur.source == "ai" and not cur.is_approved and cur.created_by_id is None


def auto_translate(db: Session, c: Complaint, parts=None, admin_id: int | None = None,
                   retry_drafts: bool = False) -> list[str]:
    """Write (and if safe, approve) the missing / outdated Hindi and Tamil of the given parts. Never raises for
    AI problems: they come back as warnings, and the person can generate or type the text by hand."""
    s = get_settings()
    if not s.auto_translate or not ai_status()["available"]:
        return []
    jobs = [(p, lang) for p in (c.parts if parts is None else parts) for lang in ("hi", "ta")
            if p.id and needs_translation(c, p, lang, retry_drafts)]
    if not jobs:
        return []

    def run(job):
        part, lang = job
        try:
            return job, translate_part(c, part, lang), None
        except TranslationError as e:
            return job, None, e

    with ThreadPoolExecutor(max_workers=4) as pool:   # Hindi and Tamil at the same time
        results = list(pool.map(run, jobs))

    warnings = []
    for (part, lang), result, error in results:
        name = NAMES[lang]
        label = part_label(c, part)
        if error is not None:
            warnings.append(f"{label}: {name} was not written automatically ({error.message}). Use Generate.")
            continue
        english = f"{part.description}\n{c.customer_requirements or ''}"
        # a long text is still shown complete on the TV (smaller letters), so length alone does not block approval
        problems = [w for w in result.warnings if not is_length_warning(w)] + [
            f"the number {n} is missing from the {name} text" for n in missing_numbers(english, result.text)]
        h = source_hash(c, part)
        approve = s.auto_approve_translations and not problems
        now = utcnow()
        kw = dict(complaint_id=c.id, part_id=part.id, source="ai", model_name=result.model, source_hash=h,
                  is_approved=approve, approved_at=now if approve else None, created_by_id=admin_id)
        if lang == "hi":
            part.hindi_translations.append(HindiTranslation(hindi_text=result.text, **kw))
        else:
            part.translations.append(TamilTranslation(tamil_text=result.text, **kw))
        event = "hindi" if lang == "hi" else "tamil"
        record_event(db, c, f"{event}_generated", admin_id, note=f"{label}: written automatically with {result.model}")
        if approve:
            record_event(db, c, f"{event}_auto_approved", None, note=f"{label}: passed every check")
        else:
            warnings.append(f"{label}: {name} needs a person to approve it: " + "; ".join(problems[:3]))
        db.flush()
    return warnings


def is_auto_approved(t) -> bool:
    return bool(t and t.is_approved and t.approved_by_id is None and t.source == "ai")
