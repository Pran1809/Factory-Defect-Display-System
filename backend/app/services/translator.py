"""English -> Tamil explanation using the Anthropic Messages API (server-side only)."""
import logging
import re
from dataclasses import dataclass, field

from ..config import get_settings, on_vercel
from ..models import Complaint, DefectivePart

log = logging.getLogger("translator")


def __getattr__(name):
    """`translator.anthropic`: the Anthropic library, loaded on first use.

    Loading it takes about a second, and every new Vercel instance used to pay that before answering its first
    request (most requests never call the AI). Now only a request that really calls Claude loads it."""
    if name == "anthropic":
        import anthropic
        return anthropic
    raise AttributeError(name)

MAX_SENTENCES = 2
MAX_CHARS = 200  # about what two lines of the TV hold

SYSTEM_PROMPT_TA = """You are a manufacturing quality engineer. Translate an English customer complaint into complete, accurate, natural Tamil for factory shop-floor workers.

Length and format (strict):
- The text is shown on a factory TV in at most 2 lines. Write 1 or 2 short, complete sentences in ONE paragraph, about 160 characters in total. Never more than 2 sentences. Every sentence must be finished.
- Keep the COMPLETE meaning with concise wording. Translate ONLY the defect description. State, in this order: what is wrong and where on the part, how many parts (only if the description says so), the measured value and its limit, then any stated impact. Use few words, but never leave out a number, a measurement or a specification limit, even if the text becomes a little longer.
- No headings, no title, no introduction, no conclusion, no bullet points, no numbering, no extra explanation.

Rules:
- Use simple spoken Tamil that workers understand easily.
- Keep these EXACTLY as written in English (same spelling, case, symbols, ranges, units): Product IDs, product and part names, part numbers, drawing numbers, machine numbers and specifications, batch numbers, technical terms and every measurement, for example 50.00 +/- 0.10 mm or 50.25-50.38 mm.
- Codes written in the defect description itself (capital letters with digits, such as B01, B05, M10 or TAB008703) belong to the defect: copy each one exactly, in the same place, also when it stands at the very start of the description.
- Never change, round, convert or swap any number, measurement or specification.
- Do not invent or assume anything that is not in the input (no causes, fixes or impacts). If the input states an impact, translate it.
- The complaint details (plant, customer, part name, part numbers, quantities) are background only. The TV already shows them, so do NOT copy them into your text. Use a number, name or part number only if it is written in the defect description itself.
- Output only the Tamil text. No English and no notes.

Example
Input: "12 out of 100 pipes were found with an outer diameter of 50.25-50.38 mm, exceeding the specified limit of 50.00 +/- 0.10 mm. This may cause fitting problems during assembly."
Output: 100 குழாய்களில் 12 குழாய்களின் வெளிப்புற விட்டம் 50.25-50.38 mm உள்ளது; அனுமதிக்கப்பட்ட அளவு 50.00 +/- 0.10 mm. இதனால் பொருத்தும்போது சிக்கல் ஏற்படலாம்."""

TAMIL_CHARS = re.compile(r"[஀-௿]")
HINDI_CHARS = re.compile(r"[ऀ-ॿ]")  # Devanagari
SYSTEM_PROMPT_HI = """You are a manufacturing quality engineer. Translate an English customer complaint into complete, accurate, natural Hindi for factory shop-floor workers.

Length and format (strict):
- The text is shown on a factory TV in at most 2 lines. Write 1 or 2 short, complete sentences in ONE paragraph, about 160 characters in total. Never more than 2 sentences. Every sentence must be finished. End each sentence with the Hindi full stop (।) or a full stop (.).
- Keep the COMPLETE meaning with concise wording. Translate ONLY the defect description. State, in this order: what is wrong and where on the part, how many parts (only if the description says so), the measured value and its limit, then any stated impact. Use few words, but never leave out a number, a measurement or a specification limit, even if the text becomes a little longer.
- No headings, no title, no introduction, no conclusion, no bullet points, no numbering, no extra explanation.

Rules:
- Use simple, everyday Hindi that workers understand easily.
- Keep these EXACTLY as written in English (same spelling, case, symbols, ranges, units): Product IDs, product and part names, part numbers, drawing numbers, machine numbers and specifications, batch numbers, technical terms and every measurement, for example 50.00 +/- 0.10 mm or 50.25-50.38 mm.
- Codes written in the defect description itself (capital letters with digits, such as B01, B05, M10 or TAB008703) belong to the defect: copy each one exactly, in the same place, also when it stands at the very start of the description.
- Never change, round, convert or swap any number, measurement or specification.
- Do not invent or assume anything that is not in the input (no causes, fixes or impacts). If the input states an impact, translate it.
- The complaint details (plant, customer, part name, part numbers, quantities) are background only. The TV already shows them, so do NOT copy them into your text. Use a number, name or part number only if it is written in the defect description itself.
- Output only the Hindi text. No English and no notes.

Example
Input: "12 out of 100 pipes were found with an outer diameter of 50.25-50.38 mm, exceeding the specified limit of 50.00 +/- 0.10 mm. This may cause fitting problems during assembly."
Output: 100 में से 12 पाइपों का बाहरी व्यास 50.25-50.38 mm है, जबकि सीमा 50.00 +/- 0.10 mm है। इससे असेंबली में फिटिंग की समस्या हो सकती है।"""

PROMPTS = {"ta": SYSTEM_PROMPT_TA, "hi": SYSTEM_PROMPT_HI}
SCRIPTS = {"ta": (TAMIL_CHARS, "Tamil"), "hi": (HINDI_CHARS, "Hindi")}

# A code stuck to the next word in TAFE texts ("B05Seat rail"): the AI and the checks see "B05 Seat rail".
GLUED_CODE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,3}\d{1,4})(?=[A-Z][a-z])")


def unglue(text: str) -> str:
    return GLUED_CODE.sub(r"\1 ", text or "")


def looks_like(text: str, script) -> bool:
    """Is this really Tamil / Hindi? A short defect keeps its English part names ("Deflector MTG stud ..."), so a
    good answer can have few Tamil letters: at least 6, and not much less than the English letters kept beside them."""
    native = len(script.findall(text or ""))
    latin = len(re.findall(r"[A-Za-z]", text or ""))
    return native >= 15 or (native >= 6 and native >= 0.3 * latin)


PLACEHOLDERS = re.compile(r"^\W*(n/?a|not applicable|none|null|nil|-+|tbd|todo)\W*$", re.I)


@dataclass
class TranslationResult:
    text: str
    model: str
    warnings: list[str] = field(default_factory=list)


class TranslationError(Exception):
    def __init__(self, code: str, message: str, status: int = 502, retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.status, self.retryable = code, message, status, retryable


def build_user_message(c: Complaint, part: DefectivePart, language: str = "ta") -> str:
    """The text sent to Claude for ONE defective part. Identifiers are passed through unchanged."""
    def line(label, value):
        return f"{label}: {value}" if value not in (None, "") else None

    name = SCRIPTS[language][1]
    rows = [
        line("Plant", c.plant), line("Customer", c.customer_name), line("Part name", c.part_name),
        line("Product ID", c.part_number), line("Part Number", part.part_number),
        line("Drawing number", c.drawing_number), line("Machine number", c.machine_number),
        line("Material", c.material),
        line("Batch number", c.batch_number), line("Quantity supplied", c.quantity_supplied),
        line("Quantity rejected", part.quantity_rejected), line("Defect category", part.defect_category),
    ]
    parts = ["Complaint details - background only, do NOT copy them into your text (the TV shows them already):",
             *[r for r in rows if r]]
    parts += ["", "Defect description (English):", "<<<", unglue((part.description or "").strip()), ">>>"]
    parts += ["", f"Write the {name} explanation now."]
    return "\n".join(parts)


BULLET = re.compile(r"^\s*(?:[•\-*–·]+|\d+[.)]|#+)\s*")


def tidy(text: str) -> str:
    """One plain paragraph: drop bullets, numbering and line breaks the model may still add."""
    lines = [BULLET.sub("", ln).strip() for ln in (text or "").splitlines()]
    return " ".join(ln for ln in lines if ln).strip()


SENTENCE_END = re.compile(r"[.!?।]+(?=\s|$)")


def sentence_count(text: str) -> int:
    return len(SENTENCE_END.findall(text))


def looks_complete(text: str) -> bool:
    """A finished reply ends with sentence punctuation (a cut-off reply does not)."""
    return bool(re.search(r"[.!?।][\"')\]]*\s*$", text))


def check_output(text: str, c: Complaint, part: DefectivePart, lang: str = "ta") -> list[str]:
    """Raise if the output is not real Tamil/Hindi; return warnings for identifiers that went missing."""
    script, name = SCRIPTS[lang]
    if not text or PLACEHOLDERS.match(text) or not looks_like(text, script):
        raise TranslationError("empty_translation",
                               f"The model did not return a usable {name} explanation. Please try again.",
                               retryable=True)
    source = part.description or ""
    warnings = []
    n = sentence_count(text)
    if n > MAX_SENTENCES or len(text) > MAX_CHARS:
        warnings.append(f"The {name} text has {n} sentences and {len(text)} characters. The TV shows 2 lines at a time, "
                        "so aim for 1 to 2 sentences and about 160 characters. Longer text is shown in smaller letters.")
    for label, value in (("Part Number", part.part_number), ("Part name", c.part_name), ("Product ID", c.part_number),
                         ("Plant", c.plant), ("Drawing number", c.drawing_number),
                         ("Machine number", c.machine_number), ("Batch number", c.batch_number)):
        v = (value or "").strip()
        if v and v in source and v not in text:
            warnings.append(f"{label} '{v}' appears in the complaint but not in the {name} text. Please check.")
    return warnings


def _api_reason(e: Exception) -> tuple[str, str]:
    """Anthropic's own error message and type (never contains the API key)."""
    body = getattr(e, "body", None)
    err = body.get("error", body) if isinstance(body, dict) else {}
    message = (err.get("message") if isinstance(err, dict) else None) or str(e)
    kind = (err.get("type") or "") if isinstance(err, dict) else ""
    return str(message).strip(), str(kind)


AI_OFF_MESSAGE = ("AI translation is turned off on this server. Type the explanation manually, then save and "
                  "approve it as usual.")
NO_KEY_MESSAGE = ("AI translation is not set up on this server (no Anthropic API key). Type the explanation "
                  "manually, then save and approve it as usual.")


def ai_status() -> dict:
    """Whether AI translation can be used, and why not. Never includes the key itself."""
    s = get_settings()
    if not s.ai_translation_enabled:
        return {"available": False, "reason": "disabled", "message": AI_OFF_MESSAGE}
    if not (s.anthropic_api_key or "").strip():
        return {"available": False, "reason": "not_configured", "message": NO_KEY_MESSAGE}
    return {"available": True, "reason": None, "message": None}


def _client():
    """The only place an Anthropic client is created: refused while AI translation is off or has no key."""
    s = get_settings()
    status = ai_status()
    if not status["available"]:
        raise TranslationError(status["reason"], status["message"], status=503)
    timeout, retries = s.ai_limits()   # on Vercel: kept inside the function's time limit
    import anthropic
    return anthropic.Anthropic(api_key=s.anthropic_api_key.strip(), base_url=s.anthropic_base_url or None,
                               timeout=timeout, max_retries=retries)


def _no_credit(reason: str) -> bool:
    r = reason.lower()
    return "credit balance" in r or "billing" in r or "purchase credits" in r or "insufficient" in r


SHORTEN_PROMPT = """You shorten a {name} text for a factory TV that shows about 160 characters (2 lines).
Rewrite it in at most 2 short, complete sentences and at most 150 characters, in simple {name}.
Keep the meaning of the English defect, and keep EVERY number, measurement, unit and code of the English exactly.
Drop everything else that is not needed: plant, customer, part name and part numbers (the TV shows them), and
filler words. Output only the {name} text."""


def is_length_warning(w: str) -> bool:
    """The length note only says the TV will use smaller letters: it is not an error in the translation."""
    return " characters. The TV shows" in w


def _numbers_kept(english: str, text: str) -> bool:
    from .auto_translate import missing_numbers
    return not missing_numbers(english, text)


def translate_part(c: Complaint, part: DefectivePart, language: str = "ta") -> TranslationResult:
    """One Claude call per defective part. language: "ta" (Tamil) or "hi" (Hindi). If the text is too long for the
    TV, one more call shortens it (kept only if it is complete, shorter and still has every number)."""
    resp = create_message(PROMPTS[language], build_user_message(c, part, language))
    result = _finish_translation(resp, c, part, language)
    if not any(is_length_warning(w) for w in result.warnings):
        return result
    name = SCRIPTS[language][1]
    english = (part.description or "").strip()
    try:
        resp2 = create_message(SHORTEN_PROMPT.format(name=name),
                               f"English defect:\n<<<\n{english}\n>>>\n\n{name} text to shorten:\n<<<\n{result.text}\n>>>")
        short = _finish_translation(resp2, c, part, language)
    except TranslationError as e:
        log.info("could not shorten %s for %s: %s", name, c.complaint_code, e.message)
        return result
    if len(short.text) < len(result.text) and _numbers_kept(english, short.text):
        return short
    return result


def create_message(system: str, user: str, max_tokens: int | None = None, timeout: float | None = None):
    """One Claude call with the app's settings and error handling. Raises TranslationError with a clear message.
    `timeout`: a longer limit for big answers (kept inside the hosting time limit)."""
    import anthropic
    s = get_settings()
    client = _client()
    if timeout:
        per_try, retries = s.ai_limits()
        cap = max(per_try, (s.function_max_seconds - 20.0) / (retries + 1)) if on_vercel() else timeout
        client = client.with_options(timeout=min(timeout, cap))
    args = dict(model=s.anthropic_model, max_tokens=max_tokens or s.anthropic_max_tokens, system=system,
                messages=[{"role": "user", "content": user}])
    try:
        return client.messages.create(**args)
    except anthropic.AuthenticationError:
        raise TranslationError("invalid_api_key",
                               "Anthropic rejected the API key. Check ANTHROPIC_API_KEY in backend/.env.", 502)
    except anthropic.PermissionDeniedError:
        raise TranslationError("permission_denied",
                               f"This API key cannot use the model '{s.anthropic_model}'.", 502)
    except anthropic.NotFoundError:
        raise TranslationError("model_unavailable",
                               f"The model '{s.anthropic_model}' is not available. Set ANTHROPIC_MODEL in "
                               "backend/.env to a model your account can use.", 502)
    except anthropic.RateLimitError as e:
        reason, kind = _api_reason(e)
        log.warning("Anthropic 429 for model %s: type=%s message=%s", s.anthropic_model, kind, reason)
        raise TranslationError("rate_limited",
                               f"Anthropic rate limit reached for model '{s.anthropic_model}'. Wait a minute and retry. "
                               f"Anthropic says: {reason[:300]}", 429, retryable=True)
    except anthropic.APITimeoutError:
        raise TranslationError("timeout", "Anthropic took too long to respond. Please retry.", 504, retryable=True)
    except anthropic.APIConnectionError:
        raise TranslationError("network", "Could not reach Anthropic. Check the internet connection and retry.",
                               502, retryable=True)
    except anthropic.BadRequestError as e:
        reason, kind = _api_reason(e)
        log.warning("Anthropic bad request: type=%s message=%s", kind, reason)
        if _no_credit(reason):
            raise TranslationError("insufficient_credit",
                                   "Your Anthropic account has no API credit left. Add credit under Plans & Billing "
                                   "at console.anthropic.com, then retry.", 402)
        raise TranslationError("bad_request",
                               f"Anthropic could not process this request. Anthropic says: {reason[:300]}", 502)
    except anthropic.APIStatusError as e:
        reason, kind = _api_reason(e)
        log.warning("Anthropic status %s: type=%s message=%s", e.status_code, kind, reason)
        if e.status_code == 402 or _no_credit(reason):
            raise TranslationError("insufficient_credit",
                                   "Your Anthropic account has no API credit left. Add credit under Plans & Billing "
                                   "at console.anthropic.com, then retry.", 402)
        if e.status_code in (500, 502, 503, 504, 529):
            raise TranslationError("upstream_error",
                                   "Anthropic is busy or had a temporary problem. Please retry in a moment.",
                                   502, retryable=True)
        raise TranslationError("bad_request", f"Anthropic returned an error ({e.status_code}): {reason[:300]}", 502)


def reply_text(resp) -> str:
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


def _finish_translation(resp, c: Complaint, part: DefectivePart, language: str) -> TranslationResult:
    s = get_settings()
    text = tidy("".join(b.text for b in resp.content if getattr(b, "type", "") == "text"))
    warnings = check_output(text, c, part, language)  # raises for an empty / wrong-script reply
    if resp.stop_reason == "max_tokens" or not looks_complete(text):
        # Never save a half-finished translation.
        log.warning("Tamil reply incomplete for %s (stop_reason=%s)", c.complaint_code, resp.stop_reason)
        raise TranslationError("incomplete_translation",
                               f"The {SCRIPTS[language][1]} explanation came back incomplete. Please retry. If it keeps happening, "
                               "raise ANTHROPIC_MAX_TOKENS in backend/.env.", 502, retryable=True)
    log.info("translated complaint %s with %s (%d chars)", c.complaint_code, resp.model, len(text))
    return TranslationResult(text=text, model=resp.model or s.anthropic_model, warnings=warnings)
