"""Automatic Hindi and Tamil for every defective part (typed by a person or imported from TAFE).

What runs when:
  * A part's English is new or changed (its source_hash differs from the current translation's) and the
    translation mode (translation_settings) allows automatic generation -> one Claude call per language.
    Nothing is called again while the English stays the same, so a sync never re-translates.
  * A translation a person wrote or edited (source 'manual' / 'ai_edited') is NEVER replaced automatically. When
    the English changes it becomes "Needs review"; replacing it takes an explicit, confirmed action.
  * A failed call is recorded on the part (translation_errors) and shown as "Failed". Automatic attempts stop
    after AUTO_ATTEMPTS failures for the same English; a person can always retry.
  * Automatic approval (mode B only) happens only when the text passes every check in validate().

Statuses: pending | generated | approved | failed | needs_review (see status()).
"""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Complaint, DefectivePart, HindiTranslation, TamilTranslation
from .lifecycle import current_for, hash_matches, part_label, record_event, source_hash, text_of
from .translation_settings import auto_approve, auto_generate
from .translator import (HINDI_CHARS, TAMIL_CHARS, TranslationError, ai_status, is_length_warning, looks_like,
                         translate_part, unglue)

log = logging.getLogger("auto_translate")
NAMES = {"hi": "Hindi", "ta": "Tamil"}
EVENT = {"hi": "hindi", "ta": "tamil"}
SCRIPT = {"hi": HINDI_CHARS, "ta": TAMIL_CHARS}
AUTO_ATTEMPTS = 3          # automatic tries per language for one version of the English; then only a person retries
PROTECTED = ("manual", "ai_edited")

# Hindi may write digits as Devanagari (०-९), Tamil as Tamil digits (௦-௯): compare them as 0-9
DIGITS = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
# Codes that must stay exactly as written: upper-case letters mixed with digits (2916A01401, B04, M12, ISO9001)
CODE = re.compile(r"(?<![A-Za-z0-9])(?=[A-Z0-9./-]*\d)(?=[A-Z0-9./-]*[A-Z])[A-Z0-9][A-Z0-9./-]*[A-Z0-9](?![A-Za-z0-9])")
# Words TAFE wrote without spaces ("21NOSRECDINBAREMETALCOND") are not a code: a real code never has a run of 6
# or more letters (2916A01401, ISO9001, TAB008703 and 27000031994ESBR have at most 4).
WORD_RUN = re.compile(r"[A-Z]{6,}")


def codes_in(english: str) -> list[str]:
    return [k for k in dict.fromkeys(CODE.findall(english)) if not WORD_RUN.search(k)]


UNIT = re.compile(r"\d\s*(mm|cm|µm|um|micron|kgf|kg|Nm|N·m|N|bar|psi|MPa|°C|deg|%|PCS|PC|Nos|nos|rpm|HRC|Ra|mm²)"
                  r"(?![A-Za-z])")
PLUS_MINUS = ("±", "+/-", "+/–")


def missing_numbers(english: str, translated: str) -> list[str]:
    have = set(NUMBER.findall((translated or "").translate(DIGITS)))
    return [n for n in dict.fromkeys(NUMBER.findall(english or "")) if n not in have]


def english_of(c: Complaint, part: DefectivePart) -> str:
    return unglue(part.description or "")


def validate(c: Complaint, part: DefectivePart, lang: str, text: str) -> list[str]:
    """Everything that must be checked by a person before this text may be approved automatically.
    Empty list = the text keeps every number, code, unit and identifier of the English."""
    name = NAMES[lang]
    text = text or ""
    problems = []
    if not looks_like(text, SCRIPT[lang]):
        problems.append(f"the text does not look like {name}")
    english = english_of(c, part)
    codes = codes_in(english)
    lost = [k for k in codes if k not in text]
    # a number that is only part of a missing code (01 in B01) is the same problem: say it once
    rest = english
    for k in lost:
        rest = re.sub(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])", " ", rest)
    numbers = missing_numbers(rest, text)
    problems += [f"the number {n} is missing" for n in numbers]
    problems += [f"the code {k} is missing" for k in lost]
    problems += [f"the unit {u} is missing" for u in dict.fromkeys(UNIT.findall(english)) if u not in text]
    if any(p in english for p in PLUS_MINUS) and not any(p in text for p in PLUS_MINUS):
        problems.append("the tolerance sign (+/- or ±) is missing")
    for label, value in (("part number", part.part_number), ("product ID", c.part_number),
                         ("TAFE notification", getattr(c, "notification_no", None))):
        v = (value or "").strip()
        if v and v in english and v not in text:
            problems.append(f"the {label} {v} is missing")
    return list(dict.fromkeys(problems))


# ---------------------------------------------------------------- failure records

def _errors(part: DefectivePart) -> dict:
    try:
        return json.loads(part.translation_errors or "{}") or {}
    except ValueError:
        return {}


def error_for(c: Complaint, part: DefectivePart, lang: str) -> dict | None:
    """The last failed attempt for the CURRENT English, if any."""
    e = _errors(part).get(lang)
    return e if e and hash_matches(e.get("hash"), c, part) else None


def _set_error(c: Complaint, part: DefectivePart, lang: str, error: TranslationError | None) -> None:
    errs = _errors(part)
    if error is None:
        errs.pop(lang, None)
    else:
        prev = error_for(c, part, lang) or {}
        errs[lang] = {"code": error.code, "message": error.message[:300], "retryable": error.retryable,
                      "hash": source_hash(c, part), "attempts": int(prev.get("attempts", 0)) + 1,
                      "at": utcnow().isoformat() + "Z"}
    part.translation_errors = json.dumps(errs, ensure_ascii=False) if errs else None


# ---------------------------------------------------------------- state

def is_protected(t) -> bool:
    return bool(t and t.source in PROTECTED)


def status(c: Complaint, part: DefectivePart, lang: str) -> dict:
    """pending | generated | approved | failed | needs_review, with the reasons a person should see."""
    cur = current_for(part, lang)
    err = error_for(c, part, lang)
    out = {"status": "pending", "problems": [], "error": err, "protected": is_protected(cur)}
    if not cur or not text_of(cur).strip():
        out["status"] = "failed" if err else "pending"
        return out
    if not hash_matches(cur.source_hash, c, part):
        out["status"] = "needs_review"
        out["problems"] = ["The English changed after this translation was written."]
        return out
    if cur.is_approved:
        out["status"] = "approved"
        return out
    problems = validate(c, part, lang, text_of(cur))
    out["problems"] = problems
    out["status"] = "needs_review" if problems else "generated"
    return out


def needs_translation(c: Complaint, part: DefectivePart, lang: str) -> bool:
    """True when an AUTOMATIC translation should be written now (new or changed English, nothing a person
    wrote, and not already failed too often for this English)."""
    if not (part.description or "").strip() or part.description.startswith("[Waiting"):
        return False
    cur = current_for(part, lang)
    if cur and hash_matches(cur.source_hash, c, part):
        return False
    if is_protected(cur):
        return False
    err = error_for(c, part, lang)
    return not (err and err.get("attempts", 0) >= AUTO_ATTEMPTS)


# ---------------------------------------------------------------- writing

def _call(c, part, lang):
    try:
        return translate_part(c, part, lang), None
    except TranslationError as e:
        return None, e
    except Exception as e:   # never let one translation stop a sync or a save
        log.exception("unexpected %s translation failure for %s", NAMES[lang], c.complaint_code)
        return None, TranslationError("unexpected", f"Unexpected error: {type(e).__name__}", retryable=True)


def generate(db: Session, c: Complaint, jobs: list, admin_id: int | None, may_approve: bool,
             automatic: bool) -> dict:
    """Write translations for [(part, lang), ...] (calls run in parallel). Returns {(part_id, lang): info}.
    Never raises for AI problems: failures are recorded on the part and returned."""
    if not jobs:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        results = list(pool.map(lambda j: (j, *_call(c, j[0], j[1])), jobs))
    out = {}
    for (part, lang), result, error in results:
        name, label = NAMES[lang], part_label(c, part)
        if error is not None:
            _set_error(c, part, lang, error)
            record_event(db, c, f"{EVENT[lang]}_failed", admin_id, note=f"{label}: {error.message}"[:500])
            out[(part.id, lang)] = {"ok": False, "error": error, "warning":
                                    f"{label}: {name} was not written ({error.message}). Use Retry."}
            continue
        _set_error(c, part, lang, None)
        # a long text is still shown complete on the TV (smaller letters), so length alone does not block approval
        problems = [w for w in result.warnings if not is_length_warning(w)] + validate(c, part, lang, result.text)
        approve = may_approve and not problems
        now = utcnow()
        kw = dict(complaint_id=c.id, part_id=part.id, source="ai", model_name=result.model,
                  source_hash=source_hash(c, part), is_approved=approve, approved_at=now if approve else None,
                  created_by_id=admin_id)
        if lang == "hi":
            row = HindiTranslation(hindi_text=result.text, **kw)
            part.hindi_translations.append(row)
        else:
            row = TamilTranslation(tamil_text=result.text, **kw)
            part.translations.append(row)
        how = "written automatically" if automatic else "generated"
        record_event(db, c, f"{EVENT[lang]}_generated", admin_id, note=f"{label}: {how} with {result.model}")
        if approve:
            record_event(db, c, f"{EVENT[lang]}_auto_approved", None, note=f"{label}: passed every check")
        warning = None
        # length notes never block approval, but the person still sees them (the TV uses smaller letters)
        notes = [w for w in result.warnings if is_length_warning(w)]
        if problems:
            warning = f"{label}: {name} needs review: " + "; ".join(problems[:4])
            if may_approve:   # validation blocked the automatic approval: say why in the history
                record_event(db, c, f"{EVENT[lang]}_needs_review", None,
                             note=f"{label}: not approved automatically: " + "; ".join(problems[:4]))
        if notes:
            warning = f"{warning}. {notes[0]}" if warning else f"{label}: {notes[0]}"
        out[(part.id, lang)] = {"ok": True, "row": row, "problems": problems, "approved": approve, "warning": warning}
        db.flush()
    return out


def auto_translate(db: Session, c: Complaint, parts=None, admin_id: int | None = None) -> list[str]:
    """Write the missing / outdated Hindi and Tamil of the given parts when the mode allows it (and approve them
    in mode B when every check passes). Returns warnings; never raises for AI problems."""
    if not auto_generate(db) or not ai_status()["available"]:
        return []
    jobs = [(p, lang) for p in (c.parts if parts is None else parts) for lang in ("hi", "ta")
            if p.id and needs_translation(c, p, lang)]
    done = generate(db, c, jobs, admin_id, may_approve=auto_approve(db), automatic=True)
    return [info["warning"] for info in done.values() if info.get("warning")]


def is_auto_approved(t) -> bool:
    return bool(t and t.is_approved and t.approved_by_id is None and t.source == "ai")
