"""Phase 3: process documents (PFD / Control Plan) and AI root-cause drafts."""
import json
import logging

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import ProcessDocument, RootCauseDraft
from ..security import require_admin
from ..services.lifecycle import part_label, record_event
from ..services.process_docs import DocProblem, parse_workbook
from ..services.root_cause import FIELDS, documents_for, generate
from ..services.tafe_complaints import jdump, jload
from ..services.translator import TranslationError, ai_status
from .common import err, load_part

router = APIRouter(prefix="/api/admin", tags=["process"])
log = logging.getLogger("process_docs")
MAX_DOC_MB = 4


def doc_json(d: ProcessDocument, rows: bool = False) -> dict:
    r = jload(d.rows, [])
    out = {"id": d.id, "doc_type": d.doc_type, "part_number": d.part_number, "part_name": d.part_name,
           "applies_to": d.applies_to, "doc_no": d.doc_no, "title": d.title, "original_filename": d.original_filename,
           "row_count": len(r), "uploaded_at": d.uploaded_at.isoformat(timespec="seconds") + "Z"}
    if rows:
        out["rows"] = r
    return out


def _applies(value: str | None, fallback: str | None) -> str:
    v = ",".join(x.strip().upper() for x in (value or "").split(",") if x.strip())
    if v in ("", ) and fallback:
        return fallback.upper()
    return "*" if v in ("*", "") else v


@router.get("/process-docs")
def list_docs(db: Session = Depends(get_db), admin=Depends(require_admin)):
    docs = db.execute(select(ProcessDocument).order_by(ProcessDocument.id.desc())).scalars().all()
    return [doc_json(d) for d in docs]


@router.get("/process-docs/{doc_id}")
def get_doc(doc_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    d = db.get(ProcessDocument, doc_id)
    if not d:
        err(404, "not_found", "Document not found.")
    return doc_json(d, rows=True)


@router.post("/process-docs", status_code=201)
async def upload_doc(file: UploadFile = File(...), applies_to: str | None = Form(None),
                     db: Session = Depends(get_db), admin=Depends(require_admin)):
    name = file.filename or "document.xlsx"
    if not name.lower().endswith((".xlsx", ".xlsm")):
        err(400, "wrong_type", "Upload the PFD or Control Plan as an Excel .xlsx file.")
    data = await file.read(MAX_DOC_MB * 1024 * 1024 + 1)
    if len(data) > MAX_DOC_MB * 1024 * 1024:
        err(413, "too_large", f"The file is larger than {MAX_DOC_MB} MB.")
    try:
        found = parse_workbook(data)
    except DocProblem as e:
        err(400, "bad_file", str(e))
    out = []
    for f in found:
        label = "PFD" if f["doc_type"] == "pfd" else "Control Plan"
        d = ProcessDocument(doc_type=f["doc_type"], part_number=f["part_number"], part_name=f["part_name"],
                            applies_to=_applies(applies_to, f["part_number"]), doc_no=f["doc_no"],
                            title=f"{label} {f['part_number'] or ''} {f['part_name'] or ''}".strip()[:255],
                            original_filename=name[:255], rows=jdump(f["rows"]), uploaded_by_id=admin.id)
        db.add(d)
        db.flush()
        out.append(doc_json(d))
    db.commit()
    log.info("process document %s uploaded by %s: %d sheet(s)", name, admin.username, len(out))
    return out


class DocUpdate(BaseModel):
    applies_to: str = Field(min_length=1, max_length=500)


@router.put("/process-docs/{doc_id}")
def update_doc(doc_id: int, body: DocUpdate, db: Session = Depends(get_db), admin=Depends(require_admin)):
    d = db.get(ProcessDocument, doc_id)
    if not d:
        err(404, "not_found", "Document not found.")
    d.applies_to = _applies(body.applies_to, None)
    db.commit()
    return doc_json(d)


@router.delete("/process-docs/{doc_id}")
def delete_doc(doc_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    d = db.get(ProcessDocument, doc_id)
    if not d:
        err(404, "not_found", "Document not found.")
    db.delete(d)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- root-cause drafts

def draft_json(r: RootCauseDraft) -> dict:
    return {"id": r.id, "part_id": r.part_id, "status": r.status, "content": jload(r.content, {}),
            "evidence": jload(r.evidence, {}), "model_name": r.model_name,
            "created_at": r.created_at.isoformat(timespec="seconds") + "Z",
            "reviewed_at": r.reviewed_at.isoformat(timespec="seconds") + "Z" if r.reviewed_at else None}


@router.get("/parts/{part_id}/root-cause")
def get_drafts(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id)
    rows = db.execute(select(RootCauseDraft).where(RootCauseDraft.part_id == part_id, RootCauseDraft.status != "discarded")
                      .order_by(RootCauseDraft.id.desc()).limit(5)).scalars().all()
    docs, generic = documents_for(db, part.part_number)
    return {"drafts": [draft_json(r) for r in rows], "ai": ai_status(),
            "documents": [{"id": d.id, "title": d.title} for d in docs], "generic_documents": generic}


@router.post("/parts/{part_id}/root-cause/generate")
def generate_draft(part_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    c, part = load_part(db, part_id)
    if not (part.description or "").strip() or part.description.startswith("[Waiting"):
        err(400, "no_source", "The defect description is needed first.")
    try:
        content, evidence, model = generate(db, c, part)
    except TranslationError as e:
        err(e.status, e.code, e.message, retryable=e.retryable)
    except ValueError as e:
        err(502, "bad_reply", str(e), retryable=True)
    r = RootCauseDraft(complaint_id=c.id, part_id=part.id, content=jdump(content), evidence=jdump(evidence),
                       model_name=model, created_by_id=admin.id)
    db.add(r)
    record_event(db, c, "root_cause_drafted", admin.id, note=f"{part_label(c, part)}: AI root-cause suggestion")
    db.commit()
    return draft_json(r)


class DraftUpdate(BaseModel):
    content: dict


@router.put("/root-cause/{draft_id}")
def update_draft(draft_id: int, body: DraftUpdate, db: Session = Depends(get_db), admin=Depends(require_admin)):
    r = db.get(RootCauseDraft, draft_id)
    if not r:
        err(404, "not_found", "Draft not found.")
    content = {k: body.content.get(k) for k in FIELDS}
    if len(json.dumps(content)) > 60000:
        err(413, "too_large", "The text is too long.")
    r.content = jdump(content)
    db.commit()
    return draft_json(r)


@router.post("/root-cause/{draft_id}/{action}")
def review_draft(draft_id: int, action: str, db: Session = Depends(get_db), admin=Depends(require_admin)):
    if action not in ("accept", "discard"):
        err(404, "not_found", "Unknown action.")
    r = db.get(RootCauseDraft, draft_id)
    if not r:
        err(404, "not_found", "Draft not found.")
    r.status = "accepted" if action == "accept" else "discarded"
    r.reviewed_by_id, r.reviewed_at = admin.id, utcnow()
    c, part = load_part(db, r.part_id)
    record_event(db, c, f"root_cause_{r.status}", admin.id, note=part_label(c, part))
    db.commit()
    return draft_json(r)
