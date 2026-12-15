"""Phase 2: complaint history (imported Excel register + every TAFE notification) and the analytics built on it."""
import logging
from collections import Counter, defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Complaint, HistoryComplaint, TafeNotification
from ..security import require_admin
from ..services.history_import import ImportProblem, import_register
from ..services.reference import normalize_category, plant_label
from ..services.tafe_complaints import defect_text
from .common import err

router = APIRouter(prefix="/api/admin", tags=["analytics"])
log = logging.getLogger("analytics")

MAX_IMPORT_MB = 4   # Vercel accepts request bodies up to about 4.5 MB
REPEAT_DAYS, REPEAT_MIN = 180, 3


@router.post("/history/import")
async def history_import(file: UploadFile = File(...), db: Session = Depends(get_db), admin=Depends(require_admin)):
    name = file.filename or "register.xlsx"
    if not name.lower().endswith((".xlsx", ".xlsm")):
        err(400, "wrong_type", "Upload the complaint register as an Excel .xlsx file.")
    data = await file.read(MAX_IMPORT_MB * 1024 * 1024 + 1)
    if len(data) > MAX_IMPORT_MB * 1024 * 1024:
        err(413, "too_large", f"The file is larger than {MAX_IMPORT_MB} MB. Delete empty sheets or images and try again.")
    try:
        result = import_register(db, data, name)
    except ImportProblem as e:
        err(400, "bad_file", str(e))
    log.info("history import %s by %s: %s", name, admin.username, result)
    return result


def dataset(db: Session) -> list[dict]:
    """One record per complaint: the register rows, plus TAFE notifications the register does not have."""
    out, known = [], set()
    for h in db.execute(select(HistoryComplaint)).scalars():
        out.append({"no": h.notification_no, "date": h.complaint_date, "part_number": h.part_number,
                    "part_desc": h.part_desc, "qty": h.qty or 0, "plant": h.plant, "category": h.category,
                    "text": h.nonconformance, "source": "register"})
        if h.notification_no:
            known.add(h.notification_no)
    cats = {}
    rows = db.execute(select(TafeNotification)).scalars().all()
    if rows:
        ids = [n.complaint_id for n in rows if n.complaint_id]
        if ids:
            for c in db.execute(select(Complaint).where(Complaint.id.in_(ids))).scalars():
                if c.parts:
                    cats[c.id] = c.parts[0].defect_category
    for n in rows:
        if n.notification_no in known:
            continue
        out.append({"no": n.notification_no, "date": n.notification_date, "part_number": n.part_number,
                    "part_desc": n.part_desc, "qty": n.qty or 0, "plant": n.plant,
                    "category": normalize_category(cats.get(n.complaint_id)) if cats.get(n.complaint_id) else None,
                    "text": defect_text(n), "source": "tafe"})
    return out


@router.get("/analytics")
def analytics(date_from: date | None = None, date_to: date | None = None, plant: str | None = None,
              db: Session = Depends(get_db), admin=Depends(require_admin)):
    everything = dataset(db)
    all_plants = sorted({r["plant"] for r in everything if r["plant"]})
    data = [r for r in everything if r["date"]]
    if plant:
        data = [r for r in data if (r["plant"] or "") == plant]
    if date_from:
        data = [r for r in data if r["date"] >= date_from]
    if date_to:
        data = [r for r in data if r["date"] <= date_to]
    end = date_to or (max((r["date"] for r in data), default=date.today()))

    months = defaultdict(lambda: {"count": 0, "qty": 0})
    for r in data:
        m = months[r["date"].strftime("%Y-%m")]
        m["count"] += 1
        m["qty"] += r["qty"]
    by_month = []
    if months:   # every month in the range, also the ones with no complaint on record (the time axis stays true)
        y, m = map(int, min(months).split("-"))
        last = max(months)
        while f"{y:04d}-{m:02d}" <= last:
            k = f"{y:04d}-{m:02d}"
            by_month.append({"month": k, **months.get(k, {"count": 0, "qty": 0})})
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    cat = Counter(r["category"] or "Not specified" for r in data)
    total = sum(cat.values()) or 1
    pareto, running = [], 0
    for name, count in cat.most_common():
        running += count
        pareto.append({"category": name, "count": count, "qty": sum(r["qty"] for r in data if (r["category"] or "Not specified") == name),
                       "cum_pct": round(100 * running / total, 1)})

    parts = defaultdict(list)
    for r in data:
        if r["part_number"]:
            parts[r["part_number"]].append(r)

    def part_row(pn, rows):
        rows = sorted(rows, key=lambda r: r["date"])
        return {"part_number": pn, "part_desc": next((r["part_desc"] for r in reversed(rows) if r["part_desc"]), None),
                "count": len(rows), "qty": sum(r["qty"] for r in rows), "last_date": rows[-1]["date"].isoformat(),
                "categories": [c for c, _ in Counter(r["category"] for r in rows if r["category"]).most_common(3)],
                "last_text": next((r["text"] for r in reversed(rows) if r["text"]), None)}

    top_parts = sorted((part_row(pn, rows) for pn, rows in parts.items()), key=lambda x: (-x["count"], -x["qty"]))[:15]
    recent_from = end - timedelta(days=REPEAT_DAYS)
    repeats = []
    for pn, rows in parts.items():
        recent = [r for r in rows if recent_from <= r["date"] <= end]
        if len(recent) >= REPEAT_MIN:
            repeats.append(part_row(pn, recent))
    repeats.sort(key=lambda x: (-x["count"], x["last_date"]))

    plants = Counter(r["plant"] or "Not specified" for r in data)
    hist_count = db.execute(select(func.count()).select_from(HistoryComplaint)).scalar_one()
    last_import = db.execute(select(func.max(HistoryComplaint.imported_at))).scalar_one()
    return {
        "totals": {"complaints": len(data), "qty": sum(r["qty"] for r in data), "parts": len(parts),
                   "from": min((r["date"] for r in data), default=None), "to": max((r["date"] for r in data), default=None),
                   "from_register": sum(r["source"] == "register" for r in data),
                   "from_tafe": sum(r["source"] == "tafe" for r in data)},
        "by_month": by_month, "pareto": pareto, "top_parts": top_parts, "repeat_alerts": repeats[:20],
        "repeat_rule": {"days": REPEAT_DAYS, "min": REPEAT_MIN},
        "by_plant": [{"plant": k, "label": plant_label(k) if k != "Not specified" else k, "count": v}
                     for k, v in plants.most_common()],
        "plants": [{"code": p, "label": plant_label(p)} for p in all_plants],
        "history": {"rows": hist_count, "last_import": last_import.isoformat(timespec="seconds") + "Z" if last_import else None},
    }


@router.get("/history/parts/{part_number}")
def part_history(part_number: str, limit: int = Query(50, ge=1, le=500), db: Session = Depends(get_db),
                 admin=Depends(require_admin)):
    rows = sorted((r for r in dataset(db) if r["part_number"] == part_number and r["date"]),
                  key=lambda r: r["date"], reverse=True)[:limit]
    return [{**r, "date": r["date"].isoformat()} for r in rows]
