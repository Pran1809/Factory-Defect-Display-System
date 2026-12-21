"""Read Process Flow Diagrams (PFD) and Control Plans from Excel into rows the AI can read.

The layouts differ between files, so columns are found by their HEADER TEXT (for example 'Oper No', 'Reaction plan'),
and merged cells (a value written once for several rows) are carried down to the rows below.
"""
import io
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ProcessDocument

PART_NO = re.compile(r"\b\d{4}[A-Z][0-9A-Z]{5,7}\b")


class DocProblem(ValueError):
    pass


def documents_for(db: Session, part_number: str | None) -> tuple[list[ProcessDocument], bool]:
    """(documents of this part, False), or (the generic '*' documents, True) when the part has none."""
    docs = db.execute(select(ProcessDocument)).scalars().all()
    pn = (part_number or "").strip().upper()
    mine = [d for d in docs if pn and pn in {x.strip().upper() for x in d.applies_to.split(",")}]
    if mine:
        return mine, False
    return [d for d in docs if d.applies_to.strip() == "*"], True


def _t(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%d/%m/%Y")
    return re.sub(r"\s+", " ", str(v)).strip().strip(":").strip()


def _n(v) -> str:
    return re.sub(r"[^a-z]", "", _t(v).lower())


def _after(rows, labels) -> str | None:
    """The first non-empty value to the right of a cell whose text matches one of `labels`."""
    for row in rows:
        for i, cell in enumerate(row):
            if _n(cell) in labels:
                for v in row[i + 1:]:
                    t = _t(v)
                    if t and _n(t) not in labels:
                        return t
    return None


def _kind(rows) -> str | None:
    text = " ".join(_t(c) for row in rows[:15] for c in row).upper()
    if "CONTROL PLAN" in text or any(_n(c) == "operno" for row in rows[:20] for c in row):
        return "control_plan"
    if "PROCESS FLOW" in text or any(_n(c).startswith("processno") for row in rows[:20] for c in row):
        return "pfd"
    return None


def _col_ranges(labels: list[str]) -> list[tuple[int, int, str]]:
    """[(first col, last col, label)] for each labelled header column (a label covers the empty columns after it)."""
    out = []
    idx = [i for i, l in enumerate(labels) if l]
    for k, i in enumerate(idx):
        end = idx[k + 1] - 1 if k + 1 < len(idx) else len(labels) - 1
        out.append((i, end, labels[i]))
    return out


def _value(row, a, b) -> str:
    for v in row[a:b + 1]:
        t = _t(v)
        if t:
            return t
    return ""


PFD_KEYS = [("processno", "op"), ("descriptionof", "operation"), ("special", "special"), ("machine", "machine"),
            ("processcharacteristics", "process_characteristics"), ("responsib", "responsibility")]

CP_KEYS = [("operno", "op"), ("operationdescription", "operation"), ("machine", "machine"),
           ("specialchar", "special"), ("specification", "specification"), ("evaluation", "method"),
           ("measurement", "method"), ("gauge", "gauge"), ("samplesize", "sample_size"), ("size", "sample_size"),
           ("frequency", "frequency"), ("record", "record"), ("controlmethod", "control_method"),
           ("pokayoke", "poka_yoke"), ("reaction", "reaction_plan"), ("resp", "responsibility"),
           ("product", "product_characteristic"), ("process", "process_characteristic"), ("no", "char_no")]


EXACT = {"product", "process", "size"}


def _match(label: str, keys) -> str | None:
    for pat, key in keys:
        if pat in EXACT:
            if label == pat:
                return key
        elif pat in label:
            return key
    return None


def _parse_pfd(rows) -> list[dict]:
    h = next((i for i, r in enumerate(rows) if any(_n(c).startswith("processno") for c in r)), None)
    if h is None:
        return []
    ranges = []
    for a, b, label in _col_ranges([_n(c) for c in rows[h]]):
        key = _match(label, PFD_KEYS)
        if key:
            ranges.append((a, b, key))
    # the description column often sits after the flow symbols: if not labelled, take the first text after op no
    out = []
    for r in rows[h + 1:]:
        first = next((_t(c) for c in r if _t(c)), "")
        if not re.fullmatch(r"\d{1,4}(?:\s*&\s*\d{1,4})?", first):
            continue
        rec = {}
        for a, b, key in ranges:
            v = _value(r, a, b)
            if v and v not in ("--", "-", "_ _", "_ _ _", "---"):
                rec[key] = v
        rec["op"] = first
        if "operation" not in rec:
            texts = [_t(c) for c in r if _t(c) and _t(c) != first and _t(c) not in ("--", "-")]
            if texts:
                rec["operation"] = texts[0]
        out.append(rec)
    return out


def _parse_cp(rows) -> list[dict]:
    h = next((i for i, r in enumerate(rows) if any(_n(c) == "operno" for c in r)), None)
    if h is None:
        return []
    width = max(len(r) for r in rows[h:h + 3])
    labels = []
    for col in range(width):
        parts = [_n(rows[i][col]) if col < len(rows[i]) else "" for i in range(h, min(h + 3, len(rows)))]
        labels.append("".join(parts))
    cols, used = {}, set()
    for col, label in enumerate(labels):
        key = _match(label, CP_KEYS) if label else None
        if key and key not in used:
            cols[col] = key
            used.add(key)
    start = h + 1
    while start < len(rows) and start < h + 4 and not re.match(r"\d", next((_t(c) for c in rows[start] if _t(c)), "")):
        start += 1
    out, carry = [], {}
    for r in rows[start:]:
        rec = {}
        for col, key in cols.items():
            v = _t(r[col]) if col < len(r) else ""
            if v and v not in ("--", "-", "---", "NA"):
                rec[key] = v
        if not rec:
            continue
        if rec.get("op"):
            carry = {"op": rec["op"]}
            for k in ("operation", "machine", "reaction_plan"):
                if rec.get(k):
                    carry[k] = rec[k]
        else:
            for k in ("op", "operation", "machine", "reaction_plan"):
                if k in carry and k not in rec:
                    rec[k] = carry[k]
        for k in ("operation", "machine", "reaction_plan"):
            if rec.get(k):
                carry[k] = rec[k]
        if not any(rec.get(k) for k in ("product_characteristic", "process_characteristic", "specification", "method")):
            continue
        out.append(rec)
    return out


def row_text(rec: dict) -> str:
    order = ["op", "operation", "machine", "process_characteristics", "product_characteristic",
             "process_characteristic", "specification", "method", "gauge", "sample_size", "frequency",
             "control_method", "record", "poka_yoke", "special", "responsibility", "reaction_plan"]
    return " | ".join(f"{k}: {rec[k]}" for k in order if rec.get(k))


def parse_workbook(data: bytes) -> list[dict]:
    """[{doc_type, part_number, part_name, doc_no, rows}] for each PFD / Control Plan sheet in the file."""
    try:
        from openpyxl import load_workbook  # loaded only when an Excel file is read
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as e:  # noqa: BLE001
        raise DocProblem("The file could not be opened as an Excel workbook (.xlsx).") from e
    docs = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        if not rows:
            continue
        kind = _kind(rows)
        if not kind:
            continue
        head = rows[:15]
        pn = _after(head, {"partno", "partnumber"})
        m = PART_NO.search(pn or "") or PART_NO.search(" ".join(_t(c) for r in head for c in r))
        part_number = m.group(0) if m else None
        part_name = _after(head, {"partname"})
        doc_no = _after(head, {"docno", "docrefnumber", "formatnumber"})
        recs = _parse_pfd(rows) if kind == "pfd" else _parse_cp(rows)
        if not recs:
            continue
        for rec in recs:
            rec["text"] = row_text(rec)
        docs.append({"doc_type": kind, "sheet": ws.title, "part_number": part_number, "part_name": part_name,
                     "doc_no": doc_no, "rows": recs})
    if not docs:
        raise DocProblem("No PFD or Control Plan sheet was recognised. The sheet needs a 'Process No.' (PFD) or "
                         "'Oper No' (Control Plan) header row.")
    return docs
