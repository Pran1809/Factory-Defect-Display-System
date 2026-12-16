"""A small stand-in for TAFE Channel, built from TAFE_Channel_Rejection_Pages_Report.txt: the same form ids, field
names, AJAX partial responses, View Details popup (TIPS I) and 8D report page (TIPS II). Tests only.

It also records every button the reader pressed, so tests can prove the (Open) buttons are never used."""
import re
import threading
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

LANDING = "/meta/default/wm_xt_fabricfolder/0005318647"
L1, L2, P1 = "/meta/default/wm_xt_fabricfolder/0000011968", "/meta/default/wm_xt_fabricfolder/0005318717", "/meta/default/wm_xt_fabricfolder/0000011976"


def d(s):
    return datetime.strptime(s, "%d/%m/%Y").date()


class State:
    def __init__(self):
        self.user, self.password = "vendor", "secret-pass"
        self.sessions = set()
        self.pressed = []
        self.expire_next_ajax = False
        self.logins = 0
        self.tips1 = []   # dicts: no, type, date, part, desc, qty, lot, uom, plant, rtype, status, defects, root
        self.tips2 = []
        self.page_size = 10
        self.duplicate_first = False
        self.delay = 0.0          # seconds added to every reply (to measure sync speed like a slow portal)
        self.hits = 0             # every HTTP request received
        self.fail_search = set()  # {(level, plant)}: that search answers with a server error (partial-failure tests)
        self.honour_rows = True   # False: ignore the client's asyncTable__rows (always pages of page_size)
        self.stop_paging = False  # True: paging requests answer with an empty table (a broken / short result)
        self.tips2_get_other = False  # True: the report address answers with ANOTHER notification's report
        self.after_303 = False        # the next report GET follows TAFE's own redirect (always answered correctly)
        # Like the live portal (15/12/2026): TIPS II "View Details" opens the record only when the form also sends
        # the table's row selection ("<table>__selection" = "selected:<row key>"); otherwise an EMPTY report.
        self.require_selection = True
        self.selected = {}            # session -> the TIPS II row key the last hiddenCommand selected
        self.report_by_keyid = True   # False: a report GET answers only for the selected row (not any keyid)
        # Like the live portal (16/12/2026): the report address asked for with ANOTHER row's keyid answers with the
        # report of the row selected before (4000020702 was shown when 4000020703 was asked for).
        self.keyid_shows_selected = True
        self.tips2_empty_once = set()   # notification numbers whose FIRST report is the empty layout (then correct)
        self.tips1_empty_once = set()   # the same for TIPS I "View Details"
        self.tips1_other_once = set()   # numbers whose first TIPS I popup is ANOTHER notification's
        self.expire_on_details = set()  # numbers whose first details request finds the session expired
        self.ignore_plant = False       # True: the TIPS lists show rows of every plant (TAFE ignoring the filter)
        # Like the live portal (seen 16/12/2026): the server REMEMBERS the result table's position. After paging to
        # row 11, the next search on the same open page starts at row 11 unless the request sets the table back to
        # row 1 (<table>__first = 0). A search whose remembered page is empty answers with NO table.
        self.table_pos = {}             # (session, form id) -> (first row, rows per page)
        # Like the live portal (16/12/2026): opening one TIPS list closes the other. A search on the list that is no
        # longer open answers with the bare search form (no table), which looks like "no results".
        self.open_list = {}             # session -> "I" / "II": the TIPS list opened last
        self.repeat_first_page = False  # True: "next page" answers with page 1 again (as if the page fields were ignored)
        self.resp_shifted = False     # True: the response-time number column shows the date (a broken layout)
        self.tips1_empty = False      # True: TIPS I "View Details" answers with the real, EMPTY popup layout
        # Like the live portal (observed in a browser on 15/12/2026): TIPS I "View Details" is only handled when the
        # click also sends "<table>__update" naming the clicked row (CAF processes only the rows listed there);
        # otherwise TAFE answers with the empty details layout.
        self.require_table_state = True
        self.last_details_fields = {}  # the fields of the last TIPS I "View Details" request (for tests)


REAL = Path(__file__).parent / "fixtures" / "tafe_real"


def real_page(name):
    """A sanitised copy of a real TAFE page (layout only, no record data)."""
    return (REAL / name).read_text(encoding="utf-8")


STATE = State()


def opts(name, values, selected=None):
    o = "".join(f'<option value="{v}"{" selected" if v == selected else ""}>{t}</option>' for v, t in values)
    return f'<select name="{name}">{o}</select>'


PLANTS = [("empty", "Select Plant"), ("1000", "Madurai Operations- K Patti Pl - 1000"), ("1030", "Doddaballapur Plant - 1030"), ("ALL", "ALL")]
TYPES = [("ALL", "ALL"), ("A1", "Assembly Rejection-A1"), ("N7", "Rework-N7")]


def landing_page():
    f = "jsfwmp5318676:defaultForm"
    btn = lambda i, t: f'<a id="{f}:htmlCommandButton{i}" href="#">{t}</a>'
    return f"""<html><body><form id="{f}" name="{f}" method="post" action="{LANDING}?wmp_tc=5318676&amp;wmp_rt=action&amp;wmp_tv=TV&amp;__ns=wmp5318676">
<input type="hidden" name="{f}" value="TOKEN-L"/><input type="hidden" name="__fc" value=""/>
{btn('', 'Click here for TIPS I (Open)')}{btn(1, 'Click here for TIPS II (Open)')}
{btn(2, 'Click here for TIPS I (Closed+Open, View only)')}{btn(3, 'Click here for TIPS II (Closed+Open, View only)')}
<input type="hidden" name="jsfwmp5318676:javax.faces.ViewState" value="VS-L"/></form>
<p>Logout</p></body></html>"""


def list_form(level, table=""):
    if level == "I":
        f, action, company = "jsfwmp11978:searchResultsForm", L1 + "?wmp_tc=11978&amp;wmp_rt=action&amp;wmp_tv=TV&amp;__ns=wmp11978", True
    else:
        f, action, company = "jsfwmp5318733:defaultForm", L2 + "?wmp_tc=5318733&amp;wmp_rt=action&amp;wmp_tv=TV&amp;__ns=wmp5318733", False
    comp = (opts(f"{f}:htmlInputText7", [("", "Select Company"), ("TAFE", "TAFE")]) +
            f'<input type="hidden" name="{f}:htmlInputText7__enabled" value="true"/>') if company else ""
    paging = ""   # like TAFE: no page fields in the form; the client must send <table>__first / __rows itself
    return f"""<form id="{f}" name="{f}" method="post" action="{action}">
<input type="hidden" name="{f}" value="TOKEN-{level}"/>
<input type="text" name="{f}:dateInput123545__date" value=""/><input type="text" name="{f}:dateInput__date" value=""/>
{comp}{opts(f"{f}:htmlInputText4", PLANTS)}<input type="hidden" name="{f}:htmlInputText4__enabled" value="true"/>
{opts(f"{f}:htmlInputText3", TYPES)}<input type="hidden" name="{f}:htmlInputText3__enabled" value="true"/>
<input type="hidden" name="__fc" value=""/>
<button type="button" id="{f}:button">Fetch</button><a id="{f}:excelCommandButton">Export</a>
{table}<input type="hidden" name="{f.split(':')[0]}:javax.faces.ViewState" value="VS-{level}"/></form>"""


def rows_for(level, fields):
    f = "jsfwmp11978:searchResultsForm" if level == "I" else "jsfwmp5318733:defaultForm"
    a, b = d(fields[f + ":dateInput123545__date"]), d(fields[f + ":dateInput__date"])
    plant = fields[f + ":htmlInputText4"]
    data = STATE.tips1 if level == "I" else STATE.tips2
    rows = [n for n in data if a <= d(n["date"]) <= b and (plant == "ALL" or STATE.ignore_plant or n["plant"] == plant)]
    if level == "I" and rows and STATE.duplicate_first:
        rows = rows[:1] + rows   # like the real TAFE list: the same notification on two rows
    return rows


def table_html(level, rows, first, total):
    f = "jsfwmp11978:searchResultsForm" if level == "I" else "jsfwmp5318733:defaultForm"
    t = f + ":asyncTable"
    head = ["Notification No", "Notification Type", "Notification Date", "Part Number", "Description", "Qty",
            "Lot No", "UOM", "PLANT", "Rejection Type", "Status", "Action"]
    if level == "II":
        head = head[:6] + ["UOM", "Lot No"] + head[8:]
    body = [f'<tr id="{t}:__row__template"><td></td></tr>']
    for i, n in enumerate(rows):
        vals = {"Notification No": n["no"], "Notification Type": n["type"], "Notification Date": n["date"],
                "Part Number": n["part"], "Description": n["desc"], "Qty": str(n["qty"]), "Lot No": n["lot"],
                "UOM": "PC", "PLANT": n["plant"], "Rejection Type": n["rtype"], "Status": n["status"]}
        if level == "I":
            rid = f"{t}:__row{first + i}"
            link = (f'<a id="{rid}:link" href="javascript:;CAF.model(&quot;{rid}:link&quot;).go({{\'keyid\':\'K{n["no"]}\','
                    f'\'notificationNo\':\'{n["no"]}\'}});" onclick="if(!CAF.Link.handleClick(this,event))return false;">View Details</a>')
        else:
            key = "TAFETR" + n["no"] + datetime.strptime(n["date"], "%d/%m/%Y").strftime("%Y%m%d")
            rid = f"{t}:__row{key}"
            link = (f'<a id="{rid}:selectRowLink" href="javascript:CAF.model(x).setSelected(true)">View Details</a>'
                    f'<a id="{rid}:hiddenCommand" style="display:none" href="javascript:;CAF.model(&quot;{rid}:hiddenCommand&quot;)'
                    f'.go({{\'keyid\':\'{key}\'}});"></a>')
        cells = "".join(f"<td>{vals[h]}</td>" for h in head[:-1]) + f"<td>{link}</td>"
        body.append(f'<tr id="{rid}">{cells}</tr>')
    ths = "".join(f'<th><a id="{t}:j_id{i}">{h}</a></th>' for i, h in enumerate(head))
    end = first + len(rows)
    pager = f"<span>{first + 1 if total else 0} - {end} of {total}</span>"
    return f'<div><table id="{t}"><thead><tr>{ths}</tr></thead><tbody>{"".join(body)}</tbody></table>{pager}</div>'


def partial(updates):
    ups = "".join(f'<update id="{k}"><![CDATA[{v}]]></update>' for k, v in updates.items())
    return f'<?xml version="1.0" encoding="UTF-8"?><partial-response><changes>{ups}</changes></partial-response>'


BLANK = {"no": "", "qty": "", "part": "", "defects": [""]}   # TAFE's answer when it does not know the clicked row


def details_popup(n):
    defects = "".join(f'<tr id="jsfwmp11964:taskViewForm:asyncTable:__row{i}"><td><span id="jsfwmp11964:taskViewForm:asyncTable:__row{i}:htmlOutputText2">*) {x}</span></td></tr>'
                      for i, x in enumerate(n["defects"]))
    root = n.get("root", {})
    tas = "".join(f'<textarea name="jsfwmp11964:taskViewForm:{k}" readonly>{v}</textarea>' for k, v in root.items())
    no = n.get("shown_no", n["no"])   # a test can make the popup name another notification
    return f"""<div id="jsfwmp11978:disjointForm:modalDialog"><form id="jsfwmp11964:taskViewForm">
<div id="jsfwmp11964:taskViewForm:propertyLine1"><label>Notification No.</label><span>{no}</span></div>
<div id="jsfwmp11964:taskViewForm:propertyLine231"><label>Originating Plant</label><span>{n.get("shown_plant", n["plant"])}</span></div>
<div id="jsfwmp11964:taskViewForm:propertyLine111"><label>Received Qty</label><span>{n['qty']} PC</span></div>
<div id="jsfwmp11964:taskViewForm:propertyLine1112"><label>Person Responsible</label><span>QM-022~Ashwin K (QM-022)</span></div>
<table id="jsfwmp11964:taskViewForm:asyncTable"><tr><th>Defect Description List</th></tr>{defects}</table>{tas}
<table id="jsfwmp11964:taskViewForm:asyncTable11"></table></form></div>"""


_REPORT_TOKENS = __import__('itertools').count(1)


def tips2_report(n):
    p = "jsfwmp5318820:defaultForm1"
    why = "".join(f'<tr id="{p}:tabs:asyncTable:__row{i}"><td>{w}</td></tr>' for i, w in enumerate(n.get("whys", [])))
    # like the live page: every reply carries a new token, so two replies for the same record are never identical
    token = f'<input type="hidden" name="javax.faces.ViewState" value="VS{next(_REPORT_TOKENS)}"/>'
    return f"""<html><body><form id="{p}">{token}<div id="{p}:staticCell114211">{n['defects'][0]}</div>
<div id="{p}:staticCell11112">{n['qty']}</div><div id="{p}:staticCell7">{n['part']}</div>
<div id="{p}:staticCell1142">{n.get("shown_no", n["no"])}</div><div id="{p}:staticCell11421">{n.get("shown_plant", n["plant"])}</div>
<table id="{p}:tabs:asyncTable"><tr><th>Why</th></tr>{why}</table></form><p>Logout</p></body></html>"""


def resp_page(table=""):
    f = "jsfwmp11979:defaultForm"
    return f"""<html><body><form id="{f}" name="{f}" method="post" action="{P1}?wmp_tc=11979&amp;wmp_rt=action&amp;wmp_tv=TV&amp;__ns=wmp11979">
<input type="hidden" name="{f}" value="TOKEN-P1"/>
<input type="text" name="{f}:dateInput__date"/><input type="text" name="{f}:dateInput1__date"/>
{opts(f"{f}:autocompleteTextInput", [("Empty", "Select Plant")] + PLANTS[1:3])}<input type="hidden" name="{f}:autocompleteTextInput__enabled" value="true"/>
{opts(f"{f}:htmlInputText3", [("ALL", "ALL"), ("A1 OR A2", "Assembly Rejection-A1")])}<input type="hidden" name="{f}:htmlInputText3__enabled" value="true"/>
{opts(f"{f}:htmlSelectOneMenu", [("", "Select Priority Type"), ("TIPS Methodologies I", "TIPS Methodologies I"), ("TIPS Methodologies II", "TIPS Methodologies II")])}
<input type="hidden" name="{f}:htmlSelectOneMenu__enabled" value="true"/>
<button type="button" id="{f}:button">Fetch</button>{table}
<input type="hidden" name="jsfwmp11979:javax.faces.ViewState" value="VS-P1"/></form><p>Logout</p></body></html>"""


def resp_table(fields):
    f = "jsfwmp11979:defaultForm"
    a, b = d(fields[f + ":dateInput__date"]), d(fields[f + ":dateInput1__date"])
    pr = fields[f + ":htmlSelectOneMenu"]
    level = "I" if pr.endswith(" I") else "II"
    data = STATE.tips1 if level == "I" else STATE.tips2
    rows = [n for n in data if a <= d(n["date"]) <= b and n["plant"] == fields[f + ":autocompleteTextInput"]]
    head = ["Vendor Code", "Notification No", "Notification Date", "Part No", "Part Desc", "Plant", "Notifn Type",
            "No of Days for Cont", "No of Days for Vend .CA/PA", "No of Days for Verif.", "No of Days For Orig.Conf", "Priority Type"]
    t = f + ":asyncTable"
    total = len(rows)
    if fields.get("_paging"):
        first, size = int(fields.get(t + "__first") or 0), int(fields.get(t + "__rows") or STATE.page_size)
    else:
        first, size = int(fields.get("_search_first") or 0), int(fields.get("_search_rows") or STATE.page_size)
    rows = rows[first:first + size]          # like TAFE: one page at a time
    if not rows and not fields.get("_paging"):
        return ""                            # like TAFE: no rows on the page, no table
    # like TAFE: the response-time rows are named after the part description (u_0020_ = space), so two
    # notifications for the same part have the same row id
    trs = "".join(f'<tr id="{t}:__row{n["desc"].replace(" ", "u_0020_")}"><td>{n.get("vendor", "DS1615")}</td><td>{n.get("resp_date", n["date"]) if STATE.resp_shifted else n["no"]}</td>'
                  f'<td>{n.get("resp_date", n["date"])}</td><td>{n["part"]}</td><td>{n["desc"]}</td>'
                  f'<td>{n["plant"]}</td><td>{n["type"]}</td><td>2</td><td>-</td><td>-</td><td>-</td><td>{pr}</td></tr>'
                  for i, n in enumerate(rows))
    # like TAFE: an empty first header the rows have no cell for (13 headers, 12 cells)
    table = f'<table id="{t}"><thead><tr><th></th>{"".join(f"<th>{h}</th>" for h in head)}</tr></thead><tbody>{trs}</tbody></table>'
    if fields.get("_paging"):
        return table
    return f'<div id="{f}:pager">{table}<span>1 - {len(rows)} of {total}</span></div>'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _session(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["JSESSIONID"].value if "JSESSIONID" in c else None

    def _send(self, body, ctype="text/html", cookie=None, status=200):
        if STATE.delay:
            import time
            time.sleep(STATE.delay)
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype + "; charset=UTF-8")
        if cookie:
            self.send_header("Set-Cookie", f"JSESSIONID={cookie}; Path=/")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _login_page(self, error=""):
        return (f'<html><body><form name="login" method="post" action="/login"><input type="hidden" name="csrf" value="c1"/>'
                f'<input type="text" name="username"/><input type="password" name="password"/>'
                f'<input type="submit" name="submit_login" value="Log In"/></form><div class="error">{error}</div></body></html>')

    def do_GET(self):
        STATE.hits += 1
        path = urlsplit(self.path).path
        if path == "/":
            return self._send(self._login_page() if self._session() not in STATE.sessions else "<p>Logout</p>")
        if self._session() not in STATE.sessions:
            return self._send("<p>Your session has expired. Please login again.</p>" + self._login_page())
        if path == LANDING:
            return self._send(landing_page())
        if path == "/RejRespTips1":
            STATE.table_pos.pop((self._session(), "jsfwmp11979:defaultForm"), None)   # a freshly loaded page
            return self._send(resp_page())
        if path == "/DICAReportDetailsPortlet":
            q = parse_qs(urlsplit(self.path).query)
            key = q.get("keyid", [""])[0]
            n = next((n for n in STATE.tips2 if key.startswith("TAFETR" + n["no"])), None)
            redirected, STATE.after_303 = STATE.after_303, False
            chosen = STATE.selected.get(self._session())
            if STATE.keyid_shows_selected and not redirected and chosen and chosen != key:
                n = next((x for x in STATE.tips2 if chosen.startswith("TAFETR" + x["no"])), n)
                return self._send(tips2_report(n))
            if n and n["no"] in STATE.tips2_empty_once:
                STATE.tips2_empty_once.discard(n["no"])
                return self._send(real_page("tips2_report_empty.html"))
            if STATE.require_selection and n and chosen != key and (redirected or not STATE.report_by_keyid):
                return self._send(real_page("tips2_report_empty.html"))      # TAFE: report layout, no record
            if n and STATE.tips2_get_other and not redirected:
                n = next((x for x in STATE.tips2 if x["part"] != n["part"]), n)   # a wrong page
            return self._send(tips2_report(n) if n else "<p>Not found</p>")
        self._send("not found", status=404)

    def do_POST(self):
        STATE.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        fields = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode(), keep_blank_values=True).items()}
        path = urlsplit(self.path).path
        if path == "/login":
            if fields.get("username") == STATE.user and fields.get("password") == STATE.password and fields.get("csrf") == "c1":
                sid = f"S{len(STATE.sessions) + 1}{datetime.now().timestamp()}"
                STATE.sessions.add(sid)
                STATE.logins += 1
                return self._send("<p>Welcome. Logout</p>", cookie=sid)
            return self._send(self._login_page("Invalid user name or password"))
        ajax = self.headers.get("Faces-Request") == "partial/ajax"
        sid = self._session()
        if sid not in STATE.sessions or (ajax and STATE.expire_next_ajax):
            STATE.expire_next_ajax = False
            STATE.sessions.discard(sid)
            if ajax:
                return self._send(partial({"x": "<p>Your session has expired. Please login again.</p>"}), "text/xml")
            return self._send("<p>Your session has expired. Please login again.</p>" + self._login_page())
        fc = fields.get("__fc", "")
        if fc:
            STATE.pressed.append(fc)
        if path == LANDING:
            if fc.endswith(":htmlCommandButton2"):
                STATE.open_list[sid] = "I"
                STATE.table_pos.pop((sid, "jsfwmp11978:searchResultsForm"), None)     # a freshly opened page
                return self._send(f"<html><body>{list_form('I')}<p>Logout</p></body></html>")
            if fc.endswith(":htmlCommandButton3"):
                STATE.open_list[sid] = "II"
                STATE.table_pos.pop((sid, "jsfwmp5318733:defaultForm"), None)
                return self._send(f"<html><body>{list_form('II')}<p>Logout</p></body></html>")
            return self._send("<p>EDITABLE SCREEN</p>")
        if path in (L1, L2):
            level = "I" if path == L1 else "II"
            f = "jsfwmp11978:searchResultsForm" if level == "I" else "jsfwmp5318733:defaultForm"
            p = f.split(":")[0]
            src = fields.get(f"{p}:javax.faces.source", fc)
            if level == "II" and fc.endswith(":hiddenCommand"):
                key = fields.get("keyid", "")
                assert fc.endswith(f"__row{key}:hiddenCommand"), "keyid must equal the row key"
                hit = next((x["no"] for x in STATE.tips2 if key.startswith("TAFETR" + x["no"])), None)
                if hit in STATE.expire_on_details:       # the session ran out just before this click
                    STATE.expire_on_details.discard(hit)
                    STATE.sessions.discard(sid)
                    return self._send("<p>Your session has expired. Please login again.</p>" + self._login_page())
                table = fc.split(":__row", 1)[0]
                ok = fields.get(f"{table}__selection") == f"selected:{key}"
                STATE.selected[self._session()] = key if ok else None
                STATE.after_303 = True
                self.send_response(303)
                self.send_header("Location", f"/DICAReportDetailsPortlet?wmp_rt=render&keyid={key}&passPlantValue=1030")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if level == "II" and fc.endswith(":selectRowLink"):   # only selects the row on the live portal
                return self._send(f"<html><body>{list_form('II')}<p>Logout</p></body></html>")
            if src.endswith(":link"):
                n = next((n for n in STATE.tips1 if n["no"] == fields.get("notificationNo")), None)
                assert n and fields.get("keyid") == "K" + n["no"], "wrong keyid"
                STATE.last_details_fields = dict(fields)
                if n["no"] in STATE.expire_on_details:
                    STATE.expire_on_details.discard(n["no"])
                    STATE.sessions.discard(sid)
                    return self._send(partial({"x": "<p>Your session has expired. Please login again.</p>"}), "text/xml")
                if n["no"] in STATE.tips1_other_once:     # the popup of ANOTHER notification
                    STATE.tips1_other_once.discard(n["no"])
                    other = next(x for x in STATE.tips1 if x["no"] != n["no"])
                    return self._send(partial({f"{p}:disjointForm:modalDialog": details_popup(other),
                                               f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
                empty_once = n["no"] in STATE.tips1_empty_once
                STATE.tips1_empty_once.discard(n["no"])
                local = src.rsplit(":", 2)[-2] if src.count(":") >= 2 else ""      # "__row5" from "...:__row5:link"
                table = src.rsplit(":", 2)[0]
                listed = fields.get(f"{table}__update", "").split(",")
                if STATE.tips1_empty or empty_once or (STATE.require_table_state and local not in listed):
                    popup = real_page("tips1_details_popup_empty.html")
                    m = re.search(r'<div id="jsfwmp11978:disjointForm:modalDialog".*', popup, re.S)
                    return self._send(partial({f"{p}:disjointForm:modalDialog": m.group(0) if m else popup,
                                               f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
                return self._send(partial({f"{p}:disjointForm:modalDialog": details_popup(n),
                                           f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
            if (level, fields.get(f + ":htmlInputText4")) in STATE.fail_search:
                return self._send("<p>Internal error</p>", status=500)
            rows = rows_for(level, fields)
            if src.endswith(":asyncTable"):
                first = 0 if STATE.repeat_first_page else int(fields.get(f + ":asyncTable__first") or 0)   # missing: page 1
                size = int(fields.get(f + ":asyncTable__rows") or STATE.page_size) if STATE.honour_rows else STATE.page_size
                page = [] if STATE.stop_paging else rows[first:first + size]
                STATE.table_pos[(sid, f)] = (first, size)
                return self._send(partial({f + ":asyncTable": table_html(level, page, first, len(rows)),
                                           f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
            first, size = _search_pos(sid, f, fields)
            page = rows[first:first + size]
            if STATE.open_list.get(sid, level) != level:
                page = []                                   # this list was closed by opening the other one
            table = table_html(level, page, first, len(rows)) if page else ""     # like TAFE: no rows, no table
            return self._send(partial({f: list_form(level, table), f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
        if path == P1:
            f = "jsfwmp11979:defaultForm"
            if fields.get("jsfwmp11979:javax.faces.source", "").endswith(":asyncTable"):     # next page
                if STATE.repeat_first_page:
                    fields = {**fields, f + ":asyncTable__first": "0"}
                STATE.table_pos[(sid, f)] = (int(fields.get(f + ":asyncTable__first") or 0),
                                             int(fields.get(f + ":asyncTable__rows") or STATE.page_size))
                return self._send(partial({f + ":asyncTable": resp_table({**fields, "_paging": "1"}),
                                           "jsfwmp11979:javax.faces.ViewState:0": "VS-P1c"}), "text/xml")
            first, size = _search_pos(sid, f, fields)
            table = resp_table({**fields, "_search_first": str(first), "_search_rows": str(size)})
            return self._send(partial({f: resp_page(table), "jsfwmp11979:javax.faces.ViewState:0": "VS-P1b"}), "text/xml")
        self._send("not found", status=404)


def _search_pos(sid, form_id, fields):
    """Where a search's first page starts: the row the request asks for, else the position TAFE remembered."""
    t = form_id + ":asyncTable"
    first, size = STATE.table_pos.get((sid, form_id), (0, STATE.page_size))
    if fields.get(t + "__first") not in (None, ""):
        first = int(fields[t + "__first"])
    if fields.get(t + "__rows") not in (None, ""):
        size = int(fields[t + "__rows"])
    STATE.table_pos[(sid, form_id)] = (first, size)
    return first, size


def start():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"
