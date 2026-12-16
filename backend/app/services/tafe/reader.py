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

from .client import TafeClient
from .jsf import (
    Form, TableRow, TafePageError, clean, find_form, new_viewstate, norm_notification, parse_partial, parse_table,
    refresh_form, row_keyid, row_link, soup,
)

LANDING_TIPS = "/meta/default/wm_xt_fabricfolder/0005318647"
LIST_PAGES = {"I": "/DICAReport", "II": "/DICATIPSReportPage"}
RESP_TIME_PAGE = "/RejRespTips1"
VIEW_ONLY_BUTTONS = {"I": "htmlCommandButton2", "II": "htmlCommandButton3"}
NEVER_PRESS = {"htmlCommandButton", "htmlCommandButton1"}     # "(Open)" = editable RCA/CAPA entry. Never.
PRIORITIES = {"I": "TIPS Methodologies I", "II": "TIPS Methodologies II"}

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


@dataclass
class Search:
    level: str
    date_from: date
    date_to: date
    plant: str
    rows: list[ListRow] = field(default_factory=list)
    duplicates: int = 0


class TipsList:
    """One open TIPS I or TIPS II (View only) list in the current TAFE session."""

    def __init__(self, client: TafeClient, level: str):
        self.client, self.level = client, level
        self.form: Form | None = None
        self.search: Search | None = None
        self.stale = False   # TIPS II details leave the list page: it must be opened again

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
        if self.form is None or self.stale:
            self.open()
        f = self.form
        f.enable_all()
        f.set("dateInput123545__date", fmt(date_from))
        f.set("dateInput__date", fmt(date_to))
        f.set("htmlInputText4", plant)
        f.set("htmlInputText3", "ALL")
        from ...config import get_settings
        f.set("htmlInputText7", get_settings().tafe_company, required=False)   # TIPS I only
        updates = self._fetch()
        html = "".join(updates.values())
        table = parse_table(html, ":asyncTable")
        rows = table.rows if table else []
        total = table.total if table else 0
        if table and total and total > len(rows):
            rows = self._all_pages(total, rows)
        self.search = Search(self.level, date_from, date_to, plant, [])
        seen = set()
        for r in (self._row(x) for x in rows):
            # TAFE can list one notification on several rows (and pages can overlap): keep the first row.
            # Its "View Details" shows every defect of the notification anyway.
            if r.notification_no and r.notification_no not in seen:
                seen.add(r.notification_no)
                self.search.rows.append(r)
        self.search.duplicates = len([x for x in rows]) - len(self.search.rows)
        return self.search

    def _fetch(self) -> dict:
        """Press Fetch. TAFE remembers the page of the previous search, so always ask for the first page."""
        f = self.form
        button, table_id = f"{f.id}:button", f"{f.id}:asyncTable"
        return self._ajax(button, f"{button} {f.id}", f.id,
                          extra={f"{table_id}__firstByID": "", f"{table_id}__first": "0"})

    def _all_pages(self, total: int, first_rows: list[TableRow]) -> list[TableRow]:
        f = self.form
        table_id = f"{f.id}:asyncTable"
        rows = list(first_rows)
        page = max(1, len(first_rows))
        start = len(first_rows)
        while start < total:
            self.client.check_time(25)
            # TAFE's page script creates these fields; they are not in the HTML, so they must be added here.
            updates = self._ajax(table_id, f"{table_id} {f.id}", table_id, event=False,
                                 extra={f"{table_id}__firstByID": "", f"{table_id}__first": str(start),
                                        f"{table_id}__rows": str(page)})
            t = parse_table("".join(updates.values()), ":asyncTable")
            if not t or not t.rows:
                break
            if [r.id for r in t.rows] == [r.id for r in first_rows]:
                raise TafePageError(f"TAFE sent page 1 again instead of row {start + 1} of {total}.")
            rows.extend(t.rows)
            start += len(t.rows)
        return rows

    def _row(self, r: TableRow) -> ListRow:
        row = ListRow(notification_no=norm_notification(r.cells.get("notification_no")) or "", cells=r.cells, row_id=r.id)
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
        if self.level == "I":
            return self._details_tips1(row)
        return self._details_tips2(row)

    def _clicked(self, row: ListRow) -> dict:
        """TAFE's own page script lists the rows on screen in "<table>__update". Without it TAFE does not know the
        clicked row, ignores the click and answers with a completely empty form (seen live, 15/12/2026)."""
        table_id, row_name = row.row_id.rsplit(":", 1)
        return {f"{table_id}__update": row_name}

    def _checked(self, details: dict, row: ListRow, html: str) -> dict:
        """Only accept details that name the notification we asked for: never an empty form or another one's text."""
        got = norm_notification(details.get("notification_no"))
        if got != row.notification_no:
            self.client.debug(f"tips{self.level}-details", html)
            raise TafePageError(f"TAFE opened notification {got} instead of {row.notification_no}." if got
                                else "TAFE answered with an empty details form.")
        return details

    def _details_tips1(self, row: ListRow) -> dict:
        if not row.link_id or not row.keyid:
            raise TafePageError("This TIPS I row has no 'View Details' link.")
        p = self.form.prefix
        raw_no = row.cells.get("notification_no") or row.notification_no
        updates = self._ajax(row.link_id, f"{row.link_id} {self.form.id}", f"{p}:disjointForm:modalDialog",
                             extra={"keyid": row.keyid, "notificationNo": raw_no, **self._clicked(row)})
        html = "".join(v for k, v in updates.items() if "ViewState" not in k)
        if "taskViewForm" not in html:
            self.client.debug("tips1-details", html)
            raise TafePageError("The TAFE details popup did not contain the notification form.")
        return self._checked(parse_tips1_details(html), row, html)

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
        fields.update(self._clicked(row))
        html = c.post(self.form.action, fields)          # follows the 303 to the details page
        self.stale = True                                 # we left the list page
        if "staticCell114211" not in html:
            c.debug("tips2-details", html)
            raise TafePageError("The TIPS II report page could not be opened from the list.")
        return self._checked(parse_tips2_details(html), row, html)


# ---------------------------------------------------------------- detail parsers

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
    return {"source": "tips1_popup", "notification_no": by_id.get("propertyLine1"), "defects": defects, "fields": fields,
            "properties": [[a, b] for a, b, _ in props if a or b],
            "received_qty": by_id.get("propertyLine111"), "person_responsible": by_id.get("propertyLine1112")}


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
    # The page header has cells with the same names ("Welcome, ..."), so look inside the report's own form only.
    s = s.find("form", id=re.compile(r":defaultForm1$")) or s

    def cell(ending):
        el = s.find(id=re.compile(r":" + ending + r"$"))
        return clean(el.get_text(" ")) if el else None

    what = cell("staticCell114211")
    tables = {}
    for name, label in (("asyncTable4", "containment"), ("asyncTable1", "possible_causes"),
                        ("asyncTable2", "probable_causes"), ("asyncTable", "five_why"), ("asyncTable7", "action_plan")):
        t = _table_rows(s, ":" + name)
        if t and t["rows"]:
            tables[label] = t
    return {"source": "tips2_report", "notification_no": cell("staticCell1142"), "defects": [_strip_star(what)] if what else [],
            "lot_size": cell("staticCell11112"), "team_leader": cell("staticCell"), "originator": cell("staticCell114111"),
            "part_number": cell("staticCell7"), "tables": tables}


# ---------------------------------------------------------------- page 1: response time analysis

def read_response_times(client: TafeClient, date_from: date, date_to: date, plant: str) -> dict[str, dict]:
    """{notification no: {priority_type, days_...}} from 'Rejection Notfn Resp time analysis'."""
    html = client.get(RESP_TIME_PAGE)
    form = find_form(html, client.base, contains="dateInput1__date", button="button")
    out: dict[str, dict] = {}
    for level, priority in PRIORITIES.items():
        client.check_time(25)
        form.enable_all()
        form.set("dateInput__date", fmt(date_from))
        form.set("dateInput1__date", fmt(date_to))
        form.set("autocompleteTextInput", plant)
        form.set("htmlInputText3", "ALL")
        form.set("htmlSelectOneMenu", priority)
        lst = TipsList(client, level)
        lst.form = form
        updates = lst._fetch()
        table = parse_table("".join(updates.values()), ":asyncTable")
        rows = table.rows if table else []
        if table and table.total and table.total > len(rows):
            rows = lst._all_pages(table.total, rows)
        for r in rows:
            no = norm_notification(r.cells.get("notification_no"))
            if no:
                out[no] = {k: v for k, v in r.cells.items() if k.startswith("days_") or k == "priority_type"}
                out[no].setdefault("priority_type", priority)
    return out
