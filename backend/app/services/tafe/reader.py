"""The TAFE Channel pages the Rejection Hub reads. READ-ONLY.

Safety rules, enforced in code:
  * On the "TIPS methodologies - CAPA" landing page only the two VIEW-ONLY buttons are ever pressed, and only after
    their visible text is checked to say "View only". The (Open) buttons lead to the editable RCA/CAPA screens and
    are never pressed.
  * The only requests sent are the page's own search, paging and "View Details" requests.

Where the data comes from (see TAFE_Channel_Rejection_Pages_Report.txt):
  TIPS I  list   -> notification, part, qty, lot, plant, status;  "View Details" popup -> defects, root causes, CAPA
  TIPS II list   -> the same list columns;                         details page (8D report) -> defect, 5-why, actions
  Page 1 (Rejection Notfn Resp time analysis) -> TIPS I / II and the "No of days" columns
"""
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from .client import TafeClient
from .jsf import (
    Form, SessionExpired, Table, TableRow, TafePageError, clean, find_form, new_viewstate, norm_notification,
    parse_date, parse_partial, parse_table, refresh_form, row_keyid, row_link, soup,
)

LANDING_TIPS = "/meta/default/wm_xt_fabricfolder/0005318647"
LIST_PAGES = {"I": "/DICAReport", "II": "/DICATIPSReportPage"}
RESP_TIME_PAGE = "/RejRespTips1"
TIPS2_DETAILS_PAGE = "/DICAReportDetailsPortlet"
VIEW_ONLY_BUTTONS = {"I": "htmlCommandButton2", "II": "htmlCommandButton3"}
NEVER_PRESS = {"htmlCommandButton", "htmlCommandButton1"}     # "(Open)" = editable RCA/CAPA entry. Never.
PRIORITIES = {"I": "TIPS Methodologies I", "II": "TIPS Methodologies II"}
PAGE_ROWS = 100   # rows asked for per paging request (TAFE may answer with fewer; every page is still read)
SCREEN_ROWS = 10  # rows TAFE shows on the first page of a result
DETAIL_TRIES = 2  # a details page that is empty or about another record is read once more, from a fresh search

TIPS1_TEXT_FIELDS = ("ROOT_CAUSE", "ESCAPE_ROOT_CAUSE", "SYSTEM_ROOT_CAUSE", "CAPA", "REWORK", "QTY_AT_TRANSIT",
                     "VER_REMARKS", "APPR_REMARKS")


def fmt(d: date) -> str:
    return d.strftime("%d/%m/%Y")


@dataclass
class ListRow:
    notification_no: str
    cells: dict
    link_id: str | None = None
    keyid: str | None = None
    row_key: str | None = None
    row_id: str | None = None
    # The table page this row was shown on: (first row index, page size, local ids of that page's rows).
    window: tuple[int, int, list[str]] | None = None


@dataclass
class Search:
    level: str
    date_from: date
    date_to: date
    plant: str
    rows: list[ListRow] = field(default_factory=list)
    duplicates: int = 0


def _row_key(r: TableRow) -> tuple:
    """What makes a row "the same row" when checking that TAFE moved to the next page: its id AND its contents.
    The id alone is not enough: the response-time table names each row after its PART DESCRIPTION (seen live on
    15 and 16/12/2026), so two different notifications for the same part share an id. A page TAFE did not change
    repeats both the id and every cell, so it is still caught."""
    return (r.id, tuple(sorted(r.cells.items())))


def check_listed(no: str | None, cells: dict, plant: str, date_from: date, date_to: date, what: str) -> None:
    """Every row of a search result must be a notification of the searched plant, dated inside the searched dates
    (true for every row of every live sync so far). Anything else means TAFE ignored the filter or the columns are
    not where they should be: the search fails, and no row of it is stored."""
    if not no:
        raise TafePageError(f"{what}: a result row has no notification number "
                            f"({', '.join(f'{k}={v}' for k, v in list(cells.items())[:4])}); the columns are not as expected.")
    shown_plant = clean(cells.get("plant") or "")
    if shown_plant != plant:
        raise TafePageError(f"{what}: notification {no} is listed for plant {shown_plant or '(none)'}, "
                            f"but plant {plant} was searched.")
    day = parse_date(cells.get("notification_date"))
    if day is None:
        raise TafePageError(f"{what}: notification {no} has no readable date "
                            f"({cells.get('notification_date')!r}); the columns are not as expected.")
    if not date_from <= day <= date_to:
        raise TafePageError(f"{what}: notification {no} is dated {day:%d/%m/%Y}, outside the searched dates "
                            f"{fmt(date_from)} to {fmt(date_to)}.")


def search_reply_table(updates: dict, form: Form, what: str, client: TafeClient) -> Table | None:
    """The result table of a search reply. No table is a search with no rows ONLY when the reply is the search
    form itself (that is how TAFE answers an empty search); any other reply is unexpected and fails the search.
    A first page that is full but shows no "... of N" count could hide more pages, so it also fails."""
    html = "".join(updates.values())
    table = parse_table(html, ":asyncTable")
    if table is None:
        if form.id not in updates:
            client.debug(what.replace(" ", "-").lower(), html)
            raise TafePageError(f"{what}: TAFE's reply was neither a result table nor the search page.")
        return None
    if table.rows and not table.total_shown and len(table.rows) >= SCREEN_ROWS:
        raise TafePageError(f"{what}: TAFE showed {len(table.rows)} rows but not how many there are in all, "
                            "so further pages could be missed.")
    return table


def from_row_one(form: Form) -> None:
    """Every NEW search must ask for the result table from row 1. TAFE's server remembers where the table was
    (seen live on 16/12/2026): after a search paged to row 11 (plant 1000, 11 TIPS I rows), the next search on the
    same open page started at row 11 - plant 1030 has 4 rows, so TAFE sent no table and TIPS I for Doddaballapur
    was read as '0 found' in every sync. Sending the table's first row (0) and page size with the search resets it
    (checked live: 0 rows without it, all 4 with it)."""
    t = f"{form.id}:asyncTable"
    form.fields[f"{t}__first"] = "0"
    form.fields[f"{t}__rows"] = str(SCREEN_ROWS)


class TipsList:
    """One open TIPS I or TIPS II (View only) list in the current TAFE session."""

    def __init__(self, client: TafeClient, level: str):
        self.client, self.level = client, level
        self.form: Form | None = None
        self.search: Search | None = None
        self.stale = False   # TIPS II details leave the list page: it must be opened again
        self.detail_retries = 0   # details read a second time (after an empty or wrong page)
        # which rows each page of the last result showed (TAFE needs it for "View Details"). Set here too, because
        # the response-time report pages through a list that never ran run_search().
        self._windows = {}

    # ------------------------------------------------------------ open
    def open(self) -> None:
        c = self.client
        html = c.get(LANDING_TIPS)
        wanted = VIEW_ONLY_BUTTONS[self.level]
        landing = find_form(html, c.base, button=wanted)
        button_id = f"{landing.id}:{wanted}"
        label = landing.buttons.get(button_id, "")
        tail = button_id.rsplit(":", 1)[-1]
        if tail in NEVER_PRESS or "view only" not in label.lower():
            raise TafePageError(f"Safety stop: the TIPS {self.level} button on TAFE does not say 'View only' "
                                f"(it says '{label[:60]}'). Nothing was pressed.")
        fields = dict(landing.fields)
        fields["__fc"] = button_id
        c.tips_page = self       # the TIPS list now open in this session (see run_search)
        page = c.post(landing.action, fields)
        try:
            self.form = find_form(page, c.base, contains="dateInput123545__date")
        except TafePageError:
            page = c.get(LIST_PAGES[self.level])
            self.form = find_form(page, c.base, contains="dateInput123545__date")
        self.stale = False

    # ------------------------------------------------------------ AJAX
    def _ajax(self, source: str, execute: str, render: str, *, event: bool = True, extra: dict | None = None):
        f, p = self.form, self.form.prefix
        fields = dict(f.fields)
        fields.update({"__forms": f.id, f"{p}:javax.faces.source": source,
                       f"{p}:javax.faces.partial.execute": execute, f"{p}:javax.faces.partial.render": render,
                       f"{p}:javax.faces.partial.ajax": "true"})
        if event:
            fields["__fc"] = source
            fields[f"{p}:javax.faces.behavior.event"] = "action"
        if extra:
            fields.update(extra)
        reply = self.client.post(f.action, fields, ajax=True)
        try:
            updates = parse_partial(reply)
        except TafePageError:
            self.client.debug(f"tips{self.level}-ajax", reply)
            raise
        vs = new_viewstate(updates)
        if vs:
            self.form.fields[f"{p}:javax.faces.ViewState"] = vs
        if f.id in updates:
            refresh_form(self.form, updates[f.id], self.client.base)
        return updates

    # ------------------------------------------------------------ search
    def run_search(self, date_from: date, date_to: date, plant: str) -> Search:
        # Opening the OTHER TIPS list in the same session kills this one (seen live on 16/12/2026: after the TIPS II
        # list was opened, a search on the already-open TIPS I page answered with the bare search form - no table -
        # which reads exactly like "0 found"; that is why TIPS I for plant 1030, searched after TIPS II 1000, was
        # always empty). So a list is opened again unless it is the one open now.
        if self.form is None or self.stale or getattr(self.client, "tips_page", None) is not self:
            self.open()
        f = self.form
        f.enable_all()
        f.set("dateInput123545__date", fmt(date_from))
        f.set("dateInput__date", fmt(date_to))
        f.set("htmlInputText4", plant)
        f.set("htmlInputText3", "ALL")
        from ...config import get_settings
        f.set("htmlInputText7", get_settings().tafe_company, required=False)   # TIPS I only
        from_row_one(f)
        button = f"{f.id}:button"
        updates = self._ajax(button, f"{button} {f.id}", f.id)
        what = f"TIPS {self.level} search"
        table = search_reply_table(updates, f, what, self.client)
        rows = table.rows if table else []
        total = table.total if table else 0
        self._windows = {}
        self._note_window(0, len(rows), rows)
        if total > len(rows):
            rows = self._all_pages(total, rows)
        self.search = Search(self.level, date_from, date_to, plant, [])
        seen = set()
        for r in (self._row(x) for x in rows):
            check_listed(r.notification_no, r.cells, plant, date_from, date_to, what)
            # TAFE can list one notification on several rows: keep the first row (counted as a duplicate).
            # Its "View Details" shows every defect of the notification anyway.
            if r.notification_no not in seen:
                seen.add(r.notification_no)
                self.search.rows.append(r)
        self.search.duplicates = len([x for x in rows]) - len(self.search.rows)
        return self.search

    def _all_pages(self, total: int, first_rows: list[TableRow]) -> list[TableRow]:
        """Every row of the result. Asks for PAGE_ROWS rows per request (TAFE answers with as many as it allows)
        and checks that all `total` rows arrived: a short result is an error, never silently fewer rows."""
        f = self.form
        table_id = f"{f.id}:asyncTable"
        rows = list(first_rows)
        seen = {_row_key(r) for r in rows}
        start = len(first_rows)
        size = max(PAGE_ROWS, len(first_rows))
        try:
            self._read_pages(f, table_id, total, rows, seen, start, size)
        finally:
            # the page fields belong to this paging only: a later search on the same form must start at row 1
            f.fields.pop(f"{table_id}__first", None)
            f.fields.pop(f"{table_id}__rows", None)
        if len(rows) < total:
            raise TafePageError(f"TAFE said {total} rows but only {len(rows)} could be read (paging stopped early). "
                                "The search is reported as failed so that no rows are missed silently.")
        return rows

    def _read_pages(self, f, table_id: str, total: int, rows: list, seen: set, start: int, size: int) -> None:
        while start < total:
            self.client.check_time(25)
            # TAFE's forms have no page fields: its page script adds them to the request (seen live on 15/12/2026),
            # so they are always sent here too
            f.fields[f"{table_id}__first"] = str(start)
            f.fields[f"{table_id}__rows"] = str(size)
            updates = self._ajax(table_id, f"{table_id} {f.id}", table_id, event=False)
            t = parse_table("".join(updates.values()), ":asyncTable")
            if not t or not t.rows:
                break
            if len(t.rows) > size:
                raise TafePageError(f"TAFE answered the request for {size} rows from row {start + 1} with "
                                    f"{len(t.rows)} rows; the page is not as expected.")
            again = [r for r in t.rows if _row_key(r) in seen]
            if again:
                raise TafePageError(f"TAFE answered the request for rows {start + 1}-{start + size} with rows that were "
                                    "already read (the page did not change). The search is reported as failed so that "
                                    "no rows are missed silently.")
            seen |= {_row_key(r) for r in t.rows}
            self._note_window(start, size, t.rows)
            rows.extend(t.rows)
            start += len(t.rows)
        if len(rows) > total:
            raise TafePageError(f"TAFE said {total} rows but sent {len(rows)}; the result is not as expected.")

    def _note_window(self, first: int, size: int, rows: list[TableRow]) -> None:
        ids = [r.id.rsplit(":", 1)[-1] for r in rows]
        for r in rows:
            self._windows[r.id] = (first, size, ids)

    def _table_state(self, row: ListRow) -> dict:
        """The table fields TAFE's own page script sends with every click in the result list (seen live on
        15/12/2026): "<table>__update" = the local ids of the rows on screen, plus the page's first row and size.
        TAFE only processes the rows named in __update, so without it the clicked row's "View Details" is never
        handled and TAFE answers with an EMPTY details form."""
        if not row.row_id or not row.window:
            return {}
        table_id = row.row_id.rsplit(":", 1)[0]
        first, size, ids = row.window
        return {f"{table_id}__update": ",".join(ids), f"{table_id}__firstByID": "",
                f"{table_id}__first": str(first), f"{table_id}__rows": str(size)}

    def _row(self, r: TableRow) -> ListRow:
        from .jsf import norm_notification
        row = ListRow(notification_no=norm_notification(r.cells.get("notification_no")) or "", cells=r.cells, row_id=r.id)
        row.window = getattr(self, "_windows", {}).get(r.id)
        if self.level == "I":
            row.link_id = row_link(r, ":link")
            k = row_keyid(r)
            if k:
                row.keyid = k[0]
                row.notification_no = row.notification_no or (norm_notification(k[1]) or "")
        else:
            row.link_id = row_link(r, ":selectRowLink")
            m = re.search(r":__row([^:\"]+)$", r.id)
            row.row_key = m.group(1) if m else None
        return row

    # ------------------------------------------------------------ details
    def details(self, row: ListRow) -> dict:
        """The details of one listed notification, checked to be THIS notification's (number, and plant where the
        page shows it). An empty page or one about another record is read once more from a fresh search of the
        list (TAFE answered that way now and then on 15 and 16/12/2026); if it is still wrong, the read fails with
        the reason, and nothing is stored for it. A session expiry is passed on (the sync signs in again)."""
        last = None
        for attempt in range(1, DETAIL_TRIES + 1):
            if attempt > 1:
                self.detail_retries += 1
                row = self._fresh_row(row)
            try:
                d = self._details(row)
                if d.get("empty"):
                    # The real portal can answer with the details layout but no record in it (seen live on
                    # 15/12/2026). That is a failed read (tried again), never stored as "no defects".
                    raise TafePageError(f"TAFE showed an empty TIPS {self.level} details page (no record data) "
                                        f"for notification {row.notification_no}.")
                check_belongs(d, row, self.level)
                return d
            except SessionExpired:
                raise
            except TafePageError as e:
                last = e
                self.stale = True    # the next attempt / row starts from a freshly opened list
        raise TafePageError(f"{last} (tried {DETAIL_TRIES} times)")

    def _fresh_row(self, row: ListRow) -> ListRow:
        """Open the list again, search again, and take this notification's row from the new result."""
        s = self.search
        self.run_search(s.date_from, s.date_to, s.plant)
        fresh = next((r for r in self.search.rows if r.notification_no == row.notification_no), None)
        if fresh is None:
            raise TafePageError(f"Notification {row.notification_no} is no longer listed by this TIPS "
                                f"{self.level} search, so its details could not be read again.")
        return fresh

    def _details(self, row: ListRow) -> dict:
        if self.stale and self.search:
            # we left the list (an earlier report, or a failed read): open it again and take this row's current ids
            row = self._fresh_row(row)
        if self.level == "I":
            return self._details_tips1(row)
        return self._details_tips2(row)

    def _details_tips1(self, row: ListRow) -> dict:
        if not row.link_id or not row.keyid:
            raise TafePageError("This TIPS I row has no 'View Details' link.")
        p = self.form.prefix
        raw_no = row.cells.get("notification_no") or row.notification_no
        updates = self._ajax(row.link_id, f"{row.link_id} {self.form.id}", f"{p}:disjointForm:modalDialog",
                             extra={**self._table_state(row), "keyid": row.keyid, "notificationNo": raw_no})
        html = "".join(v for k, v in updates.items() if "ViewState" not in k)
        if "taskViewForm" not in html:
            self.client.debug("tips1-details", html)
            raise TafePageError("The TAFE details popup did not contain the notification form.")
        return parse_tips1_details(html)

    def _details_tips2(self, row: ListRow) -> dict:
        """TIPS II "View Details" (as seen on the live portal, 14/12/2026): the link only selects the row and then
        fires the row's hidden command link. That is a NORMAL (non-AJAX) form POST with
        __fc = <row id>:hiddenCommand and keyid = the row key (TAFETR + notification no + yyyymmdd); TAFE answers
        303 and the browser GETs /DICAReportDetailsPortlet, a read-only 8D report page."""
        c = self.client
        if not row.row_key or not row.row_id:
            raise TafePageError("This TIPS II row has no row key, so its report cannot be opened.")
        fields = dict(self.form.fields)
        fields["__fc"] = f"{row.row_id}:hiddenCommand"
        fields["keyid"] = row.row_key
        # TAFE's page script (CAF.Table.writeSelectInput) keeps the selected row in "<table id>__selection" as
        # "selected:<row value>", and "View Details" first selects the row. Without it TAFE opens an empty report.
        table_id = row.row_id.rsplit(":__row", 1)[0]
        fields[f"{table_id}__selection"] = f"selected:{row.row_key}"
        fields.update(self._table_state(row))
        html = c.post(self.form.action, fields)          # follows the 303 to the details page
        self.stale = True                                 # we left the list page
        # NOTE: a report is never read from the report address with another row's keyid. Live on 16/12/2026 TAFE
        # ignored that keyid and showed the report of the row selected before (4000020702 when 4000020703 was
        # asked for), so every row is opened through the list, the way TAFE's own page does.
        if "staticCell114211" not in html and self.search:
            from ...config import get_settings
            s = get_settings()
            q = {"wmp_rt": "render", "passPlantValue": self.search.plant,
                 "passFromDateValue": fmt(self.search.date_from), "passToDateValue": fmt(self.search.date_to),
                 "passVendorValue": s.tafe_vendor, "passTypeValue": "ALL", "keyid": row.row_key}
            html = c.get(f"{TIPS2_DETAILS_PAGE}?{urlencode(q)}")
        if "staticCell114211" not in html:
            c.debug("tips2-details", html)
            raise TafePageError("The TIPS II report page could not be opened from the list.")
        return parse_tips2_details(html)


# ---------------------------------------------------------------- detail parsers

def check_belongs(d: dict, row: ListRow, level: str) -> None:
    """The details must name the row's own notification (and plant, when the page shows one); otherwise the page is
    'unexpected' and the read fails, so nothing from another record is ever stored on this one."""
    want, got = norm_notification(row.notification_no), norm_notification(d.get("notification_no"))
    if not got:
        raise TafePageError(f"The TIPS {level} details page shows no notification number, so it cannot be checked "
                            f"against notification {row.notification_no}.")
    if want and got != want:
        raise TafePageError(f"The TIPS {level} details page is for notification {got}, not {want}.")
    want_plant = clean(row.cells.get("plant") or "")
    m = re.search(r"\b(\d{4})\b", d.get("plant") or "")
    if want_plant and m and m.group(1) != want_plant:
        raise TafePageError(f"The TIPS {level} details page is for plant {m.group(1)}, not {want_plant} "
                            f"(notification {row.notification_no}).")


def _strip_star(text: str) -> str:
    return re.sub(r"^\*\)\s*", "", clean(text))


def parse_tips1_details(html: str) -> dict:
    s = soup(html)
    defects = []
    for el in s.find_all(id=re.compile(r"taskViewForm:asyncTable:__row\d+:htmlOutputText2$")):
        t = _strip_star(el.get_text(" "))
        if t:
            defects.append(t)
    fields = {}
    for name in TIPS1_TEXT_FIELDS:
        el = s.find("textarea", attrs={"name": re.compile(r":" + name + r"$")}) or \
            s.find(attrs={"id": re.compile(r":" + name + r"$")})
        if el is not None:
            v = clean(el.get_text(" ") or el.get("value") or "")
            if v:
                fields[name.lower()] = v
    props = []
    for el in s.find_all(id=re.compile(r"taskViewForm:propertyLine\d+$")):
        label_el = el.find("label") or el.find(class_=re.compile("label", re.I))
        label = clean(label_el.get_text(" ")) if label_el else ""
        full = clean(el.get_text(" "))
        value = clean(full[len(label):]) if label and full.startswith(label) else full
        props.append([label, value, el["id"].rsplit(":", 1)[-1]])
    by_id = {p[2]: p[1] for p in props}
    notification = by_id.get("propertyLine1") or None
    qty = by_id.get("propertyLine111")
    has_qty = bool(re.search(r"\d", qty or ""))
    return {"source": "tips1_popup", "defects": defects, "fields": fields,
            "properties": [[a, b] for a, b, _ in props if a or b],
            "notification_no": notification, "plant": by_id.get("propertyLine231") or None,
            "received_qty": qty if has_qty else None,
            "person_responsible": by_id.get("propertyLine1112") or None,
            "empty": not (defects or notification or has_qty or fields)}


def _table_rows(s, suffix: str) -> dict | None:
    for t in s.find_all("table", id=True):
        if t["id"].endswith(suffix):
            heads = [clean(th.get_text(" ")) for th in t.find_all("th")]
            rows = []
            for tr in t.find_all("tr", id=True):
                if ":__row" not in tr["id"] or "__template" in tr["id"]:
                    continue
                cells = [clean(td.get_text(" ")) for td in tr.find_all("td")]
                if any(cells):
                    rows.append(cells)
            return {"headers": heads, "rows": rows}
    return None


def parse_tips2_details(html: str) -> dict:
    s = soup(html)
    # The report's own form (the one with "a) What"); the portal header around it reuses ids such as staticCell.
    anchor = s.find(id=re.compile(r":staticCell114211$"))
    scope = (anchor.find_parent("form") if anchor else None) or s

    def cell(ending):
        el = scope.find(id=re.compile(r":" + ending + r"$"))
        v = clean(el.get_text(" ")) if el else ""
        return v if v and v != "-" else None

    what = cell("staticCell114211")
    tables = {}
    for name, label in (("asyncTable4", "containment"), ("asyncTable1", "possible_causes"),
                        ("asyncTable2", "probable_causes"), ("asyncTable", "five_why"), ("asyncTable7", "action_plan")):
        t = _table_rows(s, ":" + name)
        if t and t["rows"]:
            tables[label] = t
    part, notification = cell("staticCell7"), cell("staticCell1142")
    return {"source": "tips2_report", "defects": [_strip_star(what)] if what else [],
            "lot_size": cell("staticCell11112"), "team_leader": cell("staticCell"), "originator": cell("staticCell114111"),
            "part_number": part, "notification_no": notification, "plant": cell("staticCell11421"), "tables": tables,
            "empty": not (what or part or notification or tables)}


# ---------------------------------------------------------------- page 1: response time analysis

OTHER_VENDORS = "_other_vendor_rows"   # key of the count of rows of other vendors in read_response_times' result


def read_response_times(client: TafeClient, date_from: date, date_to: date, plant: str,
                        cache: dict | None = None) -> dict[str, dict]:
    """{notification no: {priority_type, days_...}} from 'Rejection Notfn Resp time analysis'.
    `cache`: keeps the open page between calls of one sync, so the next plant searches without loading it again.
    Rows whose Vendor Code is not ours are never used (only counted, under OTHER_VENDORS): on 16/12/2026 plant 1030
    listed 323 rows for two weeks and none of them matched our own notifications."""
    from ...config import get_settings
    vendor = clean(get_settings().tafe_vendor or "").upper()
    other_vendor = 0
    form = (cache or {}).get("resp_form")
    if form is None:
        html = client.get(RESP_TIME_PAGE)
        form = find_form(html, client.base, contains="dateInput1__date", button="button")
        if cache is not None:
            cache["resp_form"] = form
    out: dict[str, dict] = {}
    for level, priority in PRIORITIES.items():
        client.check_time(25)
        form.enable_all()
        form.set("dateInput__date", fmt(date_from))
        form.set("dateInput1__date", fmt(date_to))
        form.set("autocompleteTextInput", plant)
        form.set("htmlInputText3", "ALL")
        form.set("htmlSelectOneMenu", priority)
        from_row_one(form)          # TIPS II is searched on the same page right after TIPS I (which may have paged)
        lst = TipsList(client, level)
        lst.form = form
        button = f"{form.id}:button"
        updates = lst._ajax(button, f"{button} {form.id}", form.id)
        what = f"Response times ({priority})"
        table = search_reply_table(updates, form, what, client)
        rows = table.rows if table else []
        if table and table.total > len(rows):
            rows = lst._all_pages(table.total, rows)
        for r in rows:
            raw = clean(r.cells.get("notification_no") or "")
            if not re.fullmatch(r"\d{6,}", raw):
                # Never guess: a value that is not a plain number (a date, a part number) means the columns are
                # not where they should be, and nothing from this page may be stored on any notification.
                raise TafePageError(f"The response-time page shows {raw or 'nothing'!r} where the notification "
                                    f"number should be; its columns are not as expected.")
            no = norm_notification(raw)
            check_listed(no, r.cells, plant, date_from, date_to, what)
            shown_vendor = clean(r.cells.get("vendor_code") or "").upper()
            if vendor and shown_vendor and shown_vendor != vendor:
                other_vendor += 1
                continue
            out[no] = {k: v for k, v in r.cells.items() if k.startswith("days_") or k == "priority_type"}
            out[no].setdefault("priority_type", priority)
            out[no]["_plant"] = clean(r.cells.get("plant") or "")         # used to check the match, never stored
            out[no]["_date"] = clean(r.cells.get("notification_date") or "")
    if other_vendor:
        out[OTHER_VENDORS] = other_vendor
    return out
