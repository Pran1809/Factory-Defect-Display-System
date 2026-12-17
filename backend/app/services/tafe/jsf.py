"""Reading TAFE Channel pages: webMethods CAF / JSF forms, partial (AJAX) responses and result tables.

Nothing here talks to the network. Field and button ids are found by their ENDING (for example ':dateInput__date'),
never by the full id, because the portlet numbers in front (jsfwmp11978:...) may change.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup


class TafeError(Exception):
    """Something on TAFE Channel was not as expected. The message is safe to show (no tokens, no password)."""


class TafePageError(TafeError):
    pass


class SessionExpired(TafeError):
    pass


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "html.parser")


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


EXPIRED = re.compile(r"session\s+has\s+expired|please\s+login\s+again", re.I)


def looks_expired(text: str) -> bool:
    return bool(EXPIRED.search(text or ""))


def has_login_form(html: str) -> bool:
    return bool(re.search(r"<input[^>]+type=[\"']?password", html or "", re.I))


@dataclass
class Form:
    id: str
    action: str
    fields: dict[str, str] = field(default_factory=dict)
    options: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # select name -> [(value, text)]
    buttons: dict[str, str] = field(default_factory=dict)                    # element id -> visible text

    @property
    def prefix(self) -> str:
        """'jsfwmp11978' for the form 'jsfwmp11978:searchResultsForm'."""
        return self.id.split(":", 1)[0]

    def name_ending(self, suffix: str) -> str | None:
        """The full name of the field whose name ends with ':<suffix>' (or None)."""
        for name in self.fields:
            if name.endswith(":" + suffix):
                return name
        for name in self.options:
            if name.endswith(":" + suffix):
                return name
        return None

    def set(self, suffix: str, value: str, required: bool = True) -> None:
        name = self.name_ending(suffix)
        if not name:
            if required:
                raise TafePageError(f"The TAFE form {self.id} has no field ending in '{suffix}'. The page may have changed.")
            return
        self.fields[name] = value

    def enable_all(self) -> None:
        for name in list(self.fields):
            if name.endswith("__enabled"):
                self.fields[name] = "true"


def _read_form(tag, base_url: str) -> Form:
    fid = tag.get("id") or tag.get("name") or ""
    f = Form(id=fid, action=urljoin(base_url, tag.get("action") or ""))
    for el in tag.find_all(["input", "textarea", "select", "button", "a"]):
        name = el.get("name")
        if el.name == "a" or el.name == "button" or (el.name == "input" and (el.get("type") or "").lower() in ("submit", "button", "image")):
            if el.get("id"):
                f.buttons[el["id"]] = clean(el.get_text(" ") or el.get("value") or el.get("title") or "")
            continue
        if not name:
            continue
        if el.name == "input":
            kind = (el.get("type") or "text").lower()
            if kind == "file":
                continue
            if kind in ("checkbox", "radio") and not el.has_attr("checked"):
                continue
            f.fields[name] = el.get("value") or ""
        elif el.name == "textarea":
            f.fields[name] = el.get_text() or ""
        elif el.name == "select":
            opts = [(o.get("value") if o.has_attr("value") else clean(o.get_text()), clean(o.get_text()))
                    for o in el.find_all("option")]
            f.options[name] = opts
            chosen = el.find("option", selected=True)
            f.fields[name] = (chosen.get("value") if chosen and chosen.has_attr("value")
                              else clean(chosen.get_text()) if chosen else (opts[0][0] if opts else ""))
    return f


def find_form(html: str, base_url: str, *, contains: str | None = None, suffix: str | None = None,
              button: str | None = None) -> Form:
    """The first form whose id ends with `suffix` and/or that has a field ending in `contains` and/or an element
    whose id ends with `button`."""
    for tag in soup(html).find_all("form"):
        fid = tag.get("id") or tag.get("name") or ""
        if suffix and not fid.endswith(suffix):
            continue
        if contains and not tag.find(attrs={"name": lambda n: bool(n) and n.endswith(":" + contains)}):
            continue
        if button and not tag.find(id=lambda i: bool(i) and i.endswith(":" + button)):
            continue
        return _read_form(tag, base_url)
    wanted = ", ".join(x for x in (suffix and f"id ending '{suffix}'", contains and f"field '{contains}'",
                                   button and f"button '{button}'") if x)
    raise TafePageError(f"TAFE page has no form with {wanted}. The page layout may have changed.")


def refresh_form(form: Form, html: str, base_url: str) -> None:
    """After an AJAX update re-rendered the form, take its new hidden fields (paging fields appear after a search)."""
    for tag in soup(html).find_all("form"):
        if (tag.get("id") or tag.get("name")) == form.id:
            new = _read_form(tag, base_url)
            for k, v in new.fields.items():
                tail = k.rsplit(":", 1)[-1]
                if k not in form.fields or k == form.id or tail.startswith("asyncTable__"):
                    form.fields[k] = v   # new fields, the form token and the table's paging fields
            form.options.update(new.options)
            form.buttons.update(new.buttons)
            return


UPDATE = re.compile(r"<update\s+id=\"([^\"]*)\"\s*>(.*?)</update>", re.S)


def parse_partial(xml: str) -> dict[str, str]:
    """{update id: html} from a JSF <partial-response>."""
    if "<partial-response" not in (xml or ""):
        if looks_expired(xml) or has_login_form(xml):
            raise SessionExpired("The TAFE Channel session expired.")
        raise TafePageError("TAFE did not return the expected search reply.")
    m = re.search(r"<error-message>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</error-message>", xml, re.S)
    if m:
        msg = clean(m.group(1))
        if looks_expired(msg):
            raise SessionExpired("The TAFE Channel session expired.")
        raise TafePageError(f"TAFE reported an error: {msg[:200]}")
    if re.search(r"<redirect\s", xml) and looks_expired(xml):
        raise SessionExpired("The TAFE Channel session expired.")
    out = {}
    for uid, body in UPDATE.findall(xml):
        body = re.sub(r"<!\[CDATA\[|\]\]>", "", body)  # also re-joins CDATA sections that were split
        out[uid] = body
    joined = " ".join(out.values())
    if looks_expired(joined):
        raise SessionExpired("The TAFE Channel session expired.")
    return out


def new_viewstate(updates: dict[str, str]) -> str | None:
    for uid, body in updates.items():
        if "javax.faces.ViewState" in uid:
            return body.strip()
    return None


# ---------------------------------------------------------------- tables

HEADER_KEYS = [
    ("notificationno", "notification_no"), ("notifnno", "notification_no"),
    ("notificationtype", "notification_type"), ("notifntype", "notification_type"),
    ("notificationdate", "notification_date"), ("notifndate", "notification_date"),
    ("partnumber", "part_number"), ("partno", "part_number"), ("materialcode", "part_number"),
    ("partdesc", "part_desc"), ("materialdesc", "part_desc"), ("description", "part_desc"),
    ("qty", "qty"), ("lotsize", "qty"), ("lotno", "lot_no"), ("uom", "uom"), ("plant", "plant"),
    ("rejectiontype", "rejection_type"), ("status", "status"), ("prioritytype", "priority_type"),
    ("vendorcode", "vendor_code"), ("noofdaysforcont", "days_containment"), ("noofdaysforvend", "days_capa"),
    ("noofdaysforverif", "days_verification"), ("noofdaysfororig", "days_originator_confirmation"),
    ("action", "action"),
]


def header_key(text: str) -> str:
    t = re.sub(r"[^a-z0-9]", "", (text or "").lower())
    for start, key in HEADER_KEYS:
        if t == start or (len(start) > 6 and t.startswith(start)):
            return key
    return t


@dataclass
class TableRow:
    id: str
    cells: dict[str, str]
    html: str


@dataclass
class Table:
    headers: list[str]
    rows: list[TableRow]
    total: int | None       # "1 - 10 of 12" -> 12
    total_shown: bool = True   # False: the page showed no "... of N" count (then total = rows on this page)


def parse_table(html: str, id_suffix: str = ":asyncTable") -> Table | None:
    s = soup(html)
    table = None
    for t in s.find_all("table", id=True):
        if t["id"].endswith(id_suffix):
            table = t
            break
    if table is None:
        return None
    head_cells = []
    thead = table.find("thead")
    if thead:
        head_cells = thead.find_all("th")
    if not head_cells:
        first = table.find("tr")
        head_cells = first.find_all("th") if first else []
    headers = [header_key(clean(th.get_text(" "))) for th in head_cells]
    rows = []
    aligned = False
    for tr in table.find_all("tr", id=True):
        rid = tr["id"]
        if ":__row" not in rid or "__template" in rid:
            continue
        if not rid.startswith(table["id"] + ":"):
            continue   # rows of a table nested inside this one
        tds = tr.find_all("td", recursive=False) or tr.find_all("td")
        if not aligned:
            aligned = True
            named = [h for h in headers if h]
            if len(tds) < len(headers) and len(named) == len(tds):
                # TAFE's response-time table has an empty spacer header the rows have no cell for (13 headers,
                # 12 cells). Pairing by position would shift every value one column left (the date would be read
                # as the notification number), so the empty headers are dropped when that makes the counts agree.
                headers = named
        cells = {}
        for i, td in enumerate(tds):
            key = headers[i] if i < len(headers) else f"col{i}"
            cells[key] = clean(td.get_text(" "))
        rows.append(TableRow(id=rid, cells=cells, html=str(tr)))
    total = None
    container = table.find_parent() or table
    # "1 - 10 of 12", and for a single row "1 of 1" (seen live on 15/12/2026)
    m = re.search(r"(\d+)\s*(?:-\s*(\d+)\s*)?of\s*(\d+)", clean(container.get_text(" ")))
    if m:
        total = int(m.group(3))
    elif rows:
        total = len(rows)
    return Table(headers=headers, rows=rows, total=total if total is not None else 0, total_shown=bool(m))


KEYID = re.compile(r"'keyid'\s*:\s*'([^']*)'\s*,\s*'notificationNo'\s*:\s*'([^']*)'")


def row_link(row: TableRow, ending: str) -> str | None:
    m = re.search(r"id=\"([^\"]*" + re.escape(ending) + r")\"", row.html)
    return m.group(1) if m else None


def row_keyid(row: TableRow) -> tuple[str, str] | None:
    m = KEYID.search(row.html.replace("&quot;", '"').replace("&#39;", "'"))
    return (m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------- values

def norm_notification(value) -> str | None:
    """Digits only, without leading zeros: '006000303343' -> '6000303343'. None when there are no digits."""
    digits = re.sub(r"\D", "", str(value or ""))
    digits = digits.lstrip("0")
    return digits or None


def parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = clean(str(value or ""))
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_int(value) -> int | None:
    m = re.search(r"-?\d+(?:\.\d+)?", str(value or "").replace(",", ""))
    if not m:
        return None
    try:
        return int(round(float(m.group(0))))
    except ValueError:
        return None


def clean_lot(value) -> str | None:
    v = clean(str(value or ""))
    return None if not v or not v.strip("0") or v in ("-", "NA") else v


KEEP_ATTRS = ("id", "class", "name", "type", "role")   # layout attributes kept in a saved diagnostic page


def sanitize_debug(html: str, limit: int = 300_000) -> str:
    """A diagnostic copy of a TAFE page that keeps only its LAYOUT: tag names and the id / class / name / type /
    role attributes. Every text, input value, link, form address, script, style and comment is removed (texts are
    replaced by their length), so no company, part, person or session data is saved."""
    from bs4 import Comment
    s = soup(html or "")
    for t in s(["script", "style", "noscript", "iframe", "object", "embed"]):
        t.decompose()
    for c in s.find_all(string=lambda x: isinstance(x, Comment)):
        c.extract()
    for tag in s.find_all(True):
        tag.attrs = {k: v for k, v in tag.attrs.items() if k in KEEP_ATTRS}
    for node in s.find_all(string=True):
        text = str(node).strip()
        if text:
            node.replace_with(f"[{len(text)} chars]")
    out = str(s)
    return out[:limit] + ("\n<!-- cut: page longer than the limit -->" if len(out) > limit else "")


def redact(html: str) -> str:
    """Remove token values before a page is saved for debugging."""
    html = re.sub(r"(javax\.faces\.ViewState[^>]*?value=)\"[^\"]*\"", r'\1"<redacted>"', html or "")
    html = re.sub(r"(name=\"(jsfwmp\d+:[A-Za-z]+Form)\"[^>]*value=)\"[^\"]*\"", r'\1"<redacted>"', html)
    html = re.sub(r"('keyid'\s*:\s*')[^']*'", r"\1<redacted>'", html)
    html = re.sub(r"(<update id=\"[^\"]*ViewState[^\"]*\">).*?(</update>)", r"\1<redacted>\2", html, flags=re.S)
    html = re.sub(r"(wmp_tv=)[^&\"']*", r"\1<redacted>", html)
    return html
