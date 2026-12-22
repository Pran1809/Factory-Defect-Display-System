"""Repeat warning: how many EARLIER complaints the same part number had, from the imported register and from every
TAFE notification (a notification found in both is counted once)."""
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import HistoryComplaint, TafeNotification

WINDOW_DAYS = 180


class RepeatIndex:
    """The register rows and TAFE notifications of many part numbers, read in two queries in all.

    The TV feed shows every published complaint; asking the database twice per part (as repeat_info does on its own)
    made the feed slow on a remote database. Build one index for the whole feed and pass it on: same answers."""

    def __init__(self, db: Session, part_numbers):
        self.history: dict[str, list] = {}
        self.notifications: dict[str, list] = {}
        pns = sorted({(p or "").strip() for p in part_numbers} - {""})
        for i in range(0, len(pns), 500):
            chunk = pns[i:i + 500]
            for h in db.execute(select(HistoryComplaint).where(HistoryComplaint.part_number.in_(chunk))).scalars():
                self.history.setdefault(h.part_number, []).append(h)
            for n in db.execute(select(TafeNotification).where(TafeNotification.part_number.in_(chunk))).scalars():
                self.notifications.setdefault(n.part_number, []).append(n)

    @classmethod
    def for_complaints(cls, db: Session, complaints) -> "RepeatIndex":
        return cls(db, [p.part_number for c in complaints for p in c.parts])


def repeat_info(db: Session, part_number: str | None, ref_date: date | None, own_no=None,
                index: RepeatIndex | None = None) -> dict | None:
    """own_no: the complaint's own notification number(s); they are not EARLIER complaints.
    index: rows read beforehand for many part numbers (no query here then)."""
    own = set(own_no) if isinstance(own_no, (set, list, tuple)) else ({own_no} if own_no else set())
    pn = (part_number or "").strip()
    if not pn:
        return None
    ref = ref_date or date.today()
    seen, rows = set(), []
    if index is not None:
        history, notifications = index.history.get(pn, []), index.notifications.get(pn, [])
    else:
        history = db.execute(select(HistoryComplaint).where(HistoryComplaint.part_number == pn)).scalars()
        notifications = db.execute(select(TafeNotification).where(TafeNotification.part_number == pn)).scalars()
    for h in history:
        if h.complaint_date and h.complaint_date <= ref and h.notification_no not in own:
            key = h.notification_no or f"h{h.id}"
            rows.append((h.complaint_date, h.category, key))
            if h.notification_no:
                seen.add(h.notification_no)
    for n in notifications:
        if n.notification_no in seen or n.notification_no in own or not n.notification_date:
            continue
        if n.notification_date <= ref:
            rows.append((n.notification_date, None, n.notification_no))
    # the same notification can be on two register rows (two defects): count it once
    by_key = {}
    for d, cat, key in rows:
        by_key.setdefault(key, (d, cat))
    dates = [d for d, _ in by_key.values()]
    if not dates:
        return {"part_number": pn, "count_6m": 0, "count_12m": 0, "total": 0, "last_date": None, "categories": []}
    six, year = ref - timedelta(days=WINDOW_DAYS), ref - timedelta(days=365)
    cats = Counter(cat for _, cat in by_key.values() if cat)
    return {"part_number": pn, "count_6m": sum(d >= six for d in dates), "count_12m": sum(d >= year for d in dates),
            "total": len(dates), "last_date": max(dates).isoformat(), "categories": [c for c, _ in cats.most_common(3)]}


def complaint_repeat(db: Session, c, index: RepeatIndex | None = None) -> dict | None:
    """The part of this complaint with the most earlier complaints in the last 6 months (None if none)."""
    best = None
    own = {n.notification_no for n in c.tafe_notifications} if c.group_key else c.notification_no
    for p in c.parts:
        info = repeat_info(db, p.part_number, c.inspection_date, own, index)
        if info and (best is None or (info["count_6m"], info["total"]) > (best["count_6m"], best["total"])):
            best = info
    return best
