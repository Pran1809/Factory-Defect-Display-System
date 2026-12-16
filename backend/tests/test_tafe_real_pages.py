"""The details readers against the REAL TAFE page layouts (sanitised copies in fixtures/tafe_real/).

On 15/12/2026 the live portal answered the app's "View Details" with the details layout but no record in it. These
tests pin down: (1) such an empty page is recognised as empty (never stored as "a record without defects"), and
(2) when the same real layout holds a record, every field is read from the right element. The values put into the
layout here are synthetic."""
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from app.services.tafe.jsf import TafePageError
from app.services.tafe.reader import ListRow, TipsList, parse_tips1_details, parse_tips2_details

REAL = Path(__file__).parent / "fixtures" / "tafe_real"


def page(name: str) -> str:
    return (REAL / name).read_text(encoding="utf-8")


def fill(html: str, values: dict[str, str]) -> str:
    """Put a value into the element whose id ENDS with each key (a property line gets it in its value box)."""
    s = BeautifulSoup(html, "html.parser")
    for ending, value in values.items():
        el = s.find(id=re.compile(re.escape(ending) + "$"))
        assert el is not None, f"the real layout has no element ending {ending}"
        box = el.find(class_="portlet-form-field") if "propertyLine" in ending else el
        box.clear()
        box.append(value)
    return str(s)


# ---------------------------------------------------------------- TIPS I popup

def test_real_tips1_popup_without_a_record_is_empty():
    d = parse_tips1_details(page("tips1_details_popup_empty.html"))
    assert d["empty"] is True
    assert d["defects"] == [] and d["notification_no"] is None and d["received_qty"] is None   # " PC" is no qty


def test_real_tips1_popup_with_a_record_is_read_from_the_right_fields():
    html = fill(page("tips1_details_popup_empty.html"), {
        "taskViewForm:asyncTable:__row0:htmlOutputText2": "*) Burr on the flange face",
        "taskViewForm:propertyLine1": "6000000001",
        "taskViewForm:propertyLine111": "4 PC",
        "taskViewForm:ROOT_CAUSE": "Deburring skipped",
    })
    d = parse_tips1_details(html)
    assert d["empty"] is False
    assert d["defects"] == ["Burr on the flange face"]
    assert d["notification_no"] == "6000000001" and d["received_qty"] == "4 PC"
    assert d["fields"]["root_cause"] == "Deburring skipped"


# ---------------------------------------------------------------- TIPS II report

def test_real_tips2_report_without_a_record_is_empty():
    d = parse_tips2_details(page("tips2_report_empty.html"))
    assert d["empty"] is True
    assert d["defects"] == [] and d["part_number"] is None and d["notification_no"] is None
    assert d["team_leader"] is None          # the portal header ("Welcome, ...") is not read as the team leader


def test_real_tips2_report_with_a_record_is_read_from_the_right_fields():
    html = fill(page("tips2_report_empty.html"), {
        "defaultForm1:staticCell114211": "*) Leak at brazed joint",
        "defaultForm1:staticCell7": "1826A00001",
        "defaultForm1:staticCell1142": "220000001",
        "defaultForm1:staticCell11112": "10",
    })
    d = parse_tips2_details(html)
    assert d["empty"] is False
    assert d["defects"] == ["Leak at brazed joint"]
    assert (d["part_number"], d["notification_no"], d["lot_size"]) == ("1826A00001", "220000001", "10")


# ---------------------------------------------------------------- the reader refuses an empty page

class _Stub(TipsList):
    def __init__(self, level, result):
        self.level, self._result = level, result
        self.detail_retries, self.stale, self.search = 0, False, None
        self.calls = 0

    def _details(self, row):
        self.calls += 1
        return self._result

    def _fresh_row(self, row):
        return row


@pytest.mark.parametrize("level,name,parser", [("I", "tips1_details_popup_empty.html", parse_tips1_details),
                                               ("II", "tips2_report_empty.html", parse_tips2_details)])
def test_an_empty_details_page_is_a_failed_read(level, name, parser):
    lst = _Stub(level, parser(page(name)))
    with pytest.raises(TafePageError, match=r"empty TIPS .* details page.*\(tried 2 times\)"):
        lst.details(ListRow(notification_no="6000000001", cells={}))
    assert lst.calls == 2 and lst.detail_retries == 1     # read once more, then reported as failed


# ---------------------------------------------------------------- details must belong to the row

def _row(no="6000000001", plant="1000"):
    return ListRow(notification_no=no, cells={"plant": plant})


def test_details_of_another_notification_or_plant_are_rejected():
    from app.services.tafe.reader import check_belongs
    check_belongs({"notification_no": "006000000001", "plant": "1000"}, _row(), "I")       # same (leading zeros)
    check_belongs({"notification_no": "6000000001", "plant": None}, _row(), "II")          # plant not shown: fine
    with pytest.raises(TafePageError, match="is for notification 6000000002, not 6000000001"):
        check_belongs({"notification_no": "6000000002", "plant": "1000"}, _row(), "I")
    with pytest.raises(TafePageError, match="is for plant 1030, not 1000"):
        check_belongs({"notification_no": "6000000001", "plant": "Doddaballapur Plant - 1030"}, _row(), "II")
    with pytest.raises(TafePageError, match="shows no notification number"):
        check_belongs({"notification_no": None, "plant": "1000"}, _row(), "I")


def test_real_layouts_report_notification_and_plant():
    d1 = parse_tips1_details(fill(page("tips1_details_popup_empty.html"), {
        "taskViewForm:asyncTable:__row0:htmlOutputText2": "*) Crack", "taskViewForm:propertyLine1": "220000002",
        "taskViewForm:propertyLine231": "1000"}))
    assert (d1["notification_no"], d1["plant"]) == ("220000002", "1000")
    d2 = parse_tips2_details(fill(page("tips2_report_empty.html"), {
        "defaultForm1:staticCell114211": "*) Leak", "defaultForm1:staticCell1142": "220000003",
        "defaultForm1:staticCell11421": "1030"}))
    assert (d2["notification_no"], d2["plant"]) == ("220000003", "1030")


# ---------------------------------------------------------------- response-time table (real layout)

def test_real_response_time_table_columns_line_up():
    """TAFE's table has an empty first header and 12 cells per row; the number must come from 'Notification No'."""
    from app.services.tafe.jsf import parse_table
    t = parse_table(page("resp_time_table.html"), ":asyncTable")
    assert len(t.rows) == 2 and t.total == 2
    first, second = (r.cells for r in t.rows)
    assert (first["notification_no"], first["notification_date"], first["plant"]) == ("6000000101", "02/12/2026", "1000")
    assert (first["part_number"], first["priority_type"], first["days_containment"]) == ("1111A00001", "TIPS Methodologies I", "-")
    assert (second["notification_no"], second["notification_type"], second["days_containment"]) == ("220000102", "N7", "3")


def test_tables_whose_headers_match_their_cells_are_unchanged():
    from app.services.tafe.jsf import parse_table
    html = ('<table id="f:asyncTable"><thead><tr><th></th><th>Notification No</th></tr></thead>'
            '<tr id="f:asyncTable:__row0"><td>x</td><td>6000000001</td></tr></table>')
    assert parse_table(html, ":asyncTable").rows[0].cells["notification_no"] == "6000000001"
