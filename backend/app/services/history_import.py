"""Import the Customer Complaint Register (Excel) into history_complaints. Safe to run again with a newer file:
rows are matched by notification number + part number + defect text and updated, never duplicated."""
import hashlib
import io
import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import HistoryComplaint
from .reference import normalize_category
from .tafe.jsf import norm_notification, parse_date, parse_int

COLUMNS = {   # normalized header -> field
    "notificationnumber": "notification_no", "notificationno": "notification_no", "date": "complaint_date",
    "partnumber": "part_number", "partno": "part_number", "description": "part_desc", "partdesc": "part_desc",
    "qty": "qty", "quantity": "qty", "plant": "plant", "detailofnonconformance": "nonconformance",
    "nonconformance": "nonconformance", "defectcategory": "category_raw", "dispositionaction": "disposition",
    "remarks": "remarks",
}


class ImportProblem(ValueError):
    pass


def _norm(h) -> str:
    return re.sub(r"[^a-z]", "", str(h or "").lower())


def _text(v, limit=None):
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return None
    t = re.sub(r"\s+", " ", str(v)).replace("<(>&<)>", "&").strip()
    if not t or t in ("-", "None"):
        return None
    return t[:limit] if limit else t


def read_register(data: bytes) -> list[dict]:
    try:
        from openpyxl import load_workbook  # loaded only when an Excel file is read
        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001 - openpyxl raises many kinds
        raise ImportProblem("The file could not be opened as an Excel workbook (.xlsx).") from e
    for ws in wb.worksheets:
        rows = ws.iter_rows(values_only=True)
        header_map = None
        out = []
        for i, row in enumerate(rows):
            if header_map is None:
                if i > 15:
                    break
                names = [_norm(c) for c in row]
                if "notificationnumber" in names or "notificationno" in names:
                    header_map = {idx: COLUMNS[n] for idx, n in enumerate(names) if n in COLUMNS}
                continue
            rec = {f: row[idx] if idx < len(row) else None for idx, f in header_map.items()}
            if not any(v not in (None, "") for v in rec.values()):
                continue
            out.append(rec)
        if header_map:
            return out
    raise ImportProblem("No sheet with a 'Notification Number' column was found.")


def import_register(db: Session, data: bytes, filename: str) -> dict:
    records = read_register(data)
    created = updated = skipped = 0
    seen = set()
    for r in records:
        no = norm_notification(r.get("notification_no"))
        when = parse_date(r.get("complaint_date"))
        part = _text(r.get("part_number"), 100)
        text = _text(r.get("nonconformance"))
        if not (no or (part and text)):
            skipped += 1
            continue
        # the same notification number can appear on several rows (different parts / defects): all are kept
        key = hashlib.sha256(f"{no or when}|{part}|{text}".encode()).hexdigest()[:40]
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        h = db.execute(select(HistoryComplaint).where(HistoryComplaint.row_key == key)).scalar_one_or_none()
        if h is None:
            h = HistoryComplaint(row_key=key)
            db.add(h)
            created += 1
        else:
            updated += 1
        raw_cat = _text(r.get("category_raw"), 120)
        h.notification_no = no
        h.complaint_date = when
        h.part_number = part
        h.part_desc = _text(r.get("part_desc"), 300)
        h.qty = parse_int(r.get("qty"))
        plant = _text(r.get("plant"), 20)
        h.plant = plant if plant and plant.isalnum() else None
        h.nonconformance = text
        h.category_raw = raw_cat
        h.category = normalize_category(raw_cat)
        h.disposition = _text(r.get("disposition"), 200)
        h.remarks = _text(r.get("remarks"), 300)
        h.source_file = filename[:255]
    db.commit()
    return {"rows_in_file": len(records), "created": created, "updated": updated, "skipped": skipped}
