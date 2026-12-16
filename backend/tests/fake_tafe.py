"""A small stand-in for TAFE Channel, built from TAFE_Channel_Rejection_Pages_Report.txt: the same form ids, field
names, AJAX partial responses, View Details popup (TIPS I) and 8D report page (TIPS II). Tests only.

It also records every button the reader pressed, so tests can prove the (Open) buttons are never used."""
import re
import threading
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
        self.wrong_popup = False
        self.first = 0    # TAFE remembers the page of the last list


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
    # As on the live portal, the paging and "__update" fields are NOT in the HTML: TAFE's page script adds them.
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
    rows = [n for n in data if a <= d(n["date"]) <= b and (plant == "ALL" or n["plant"] == plant)]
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
    return f"""<div id="jsfwmp11978:disjointForm:modalDialog"><form id="jsfwmp11964:taskViewForm">
<div id="jsfwmp11964:taskViewForm:propertyLine1"><label>Notification No. :</label><span>{n['no']}</span></div>
<div id="jsfwmp11964:taskViewForm:propertyLine111"><label>Received Qty</label><span>{n['qty']} PC</span></div>
<div id="jsfwmp11964:taskViewForm:propertyLine1112"><label>Person Responsible</label><span>QM-022~Ashwin K (QM-022)</span></div>
<table id="jsfwmp11964:taskViewForm:asyncTable"><tr><th>Defect Description List</th></tr>{defects}</table>{tas}
<table id="jsfwmp11964:taskViewForm:asyncTable11"></table></form></div>"""


def tips2_report(n):
    p = "jsfwmp5318820:defaultForm1"
    why = "".join(f'<tr id="{p}:tabs:asyncTable:__row{i}"><td>{w}</td></tr>' for i, w in enumerate(n.get("whys", [])))
    return f"""<html><body><form id="jsfwmp3578537:defaultForm"><div id="jsfwmp3578537:defaultForm:staticCell">Welcome, vendor</div></form>
<form id="{p}"><div id="{p}:staticCell">Ravi</div><div id="{p}:staticCell1142">{n['no']}</div><div id="{p}:staticCell114211">{n['defects'][0]}</div>
<div id="{p}:staticCell11112">{n['qty']}</div><div id="{p}:staticCell7">{n['part']}</div>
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
    trs = "".join(f'<tr id="{t}:__row{i}"><td>DS1615</td><td>{n["no"]}</td><td>{n["date"]}</td><td>{n["part"]}</td><td>{n["desc"]}</td>'
                  f'<td>{n["plant"]}</td><td>{n["type"]}</td><td>2</td><td>-</td><td>-</td><td>-</td><td>{pr}</td></tr>'
                  for i, n in enumerate(rows))
    return f'<table id="{t}"><thead><tr>{"".join(f"<th>{h}</th>" for h in head)}</tr></thead><tbody>{trs}</tbody></table><span>1 - {len(rows)} of {len(rows)}</span>'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _session(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["JSESSIONID"].value if "JSESSIONID" in c else None

    def _send(self, body, ctype="text/html", cookie=None, status=200):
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
        path = urlsplit(self.path).path
        if path == "/":
            return self._send(self._login_page() if self._session() not in STATE.sessions else "<p>Logout</p>")
        if self._session() not in STATE.sessions:
            return self._send("<p>Your session has expired. Please login again.</p>" + self._login_page())
        if path == LANDING:
            return self._send(landing_page())
        if path == "/RejRespTips1":
            return self._send(resp_page())
        if path == "/DICAReportDetailsPortlet":
            q = parse_qs(urlsplit(self.path).query)
            key = q.get("keyid", [""])[0]
            n = next((n for n in STATE.tips2 if key.startswith("TAFETR" + n["no"])), None)
            return self._send(tips2_report(n) if n else "<p>Not found</p>")
        self._send("not found", status=404)

    def do_POST(self):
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
                return self._send(f"<html><body>{list_form('I')}<p>Logout</p></body></html>")
            if fc.endswith(":htmlCommandButton3"):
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
                if f"__row{key}" not in fields.get(f + ":asyncTable__update", "").split(","):
                    return self._send(tips2_report(BLANK))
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
                if src.split(":")[-2] not in fields.get(f + ":asyncTable__update", "").split(","):
                    n = BLANK
                elif STATE.wrong_popup:
                    n = {**n, "no": "999999999"}
                return self._send(partial({f"{p}:disjointForm:modalDialog": details_popup(n),
                                           f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
            rows = rows_for(level, fields)
            if src.endswith(":asyncTable"):
                first = STATE.first = int(fields.get(f + ":asyncTable__first", 0))   # missing: page 1 again
                size = int(fields.get(f + ":asyncTable__rows", STATE.page_size))
                page = rows[first:first + size]
                return self._send(partial({f + ":asyncTable": table_html(level, page, first, len(rows)),
                                           f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
            first = STATE.first = int(fields.get(f + ":asyncTable__first", STATE.first))   # like TAFE: remembered
            page = rows[first:first + STATE.page_size]
            return self._send(partial({f: list_form(level, table_html(level, page, first, len(rows))),
                                       f"{p}:javax.faces.ViewState:0": "VS-NEW"}), "text/xml")
        if path == P1:
            f = "jsfwmp11979:defaultForm"
            return self._send(partial({f: resp_page(resp_table(fields)), "jsfwmp11979:javax.faces.ViewState:0": "VS-P1b"}), "text/xml")
        self._send("not found", status=404)


def start():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"
