"""FastAPI app: patient screen (/), admin screen (/admin) and their APIs."""
import hashlib
import hmac
import importlib.util
import json
import logging
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from psycopg.types.json import Jsonb
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import config, db, metrics, worker
from .embeddings import embed_query
from .pipeline import parse
from .rag import answering, llm
from .rx import routes as rx_routes, service as rx_service
from .util import parse_page_ranges, sha256_file

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("sehat")

AUDIENCES = ("asha", "anm", "cho", "mo", "programme", "facility")
TOPICS = ("health_education", "schemes", "facilities")  # labels only: search always covers all live documents
PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")
DOC_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for d in config.STAGE_DIRS:
        d.mkdir(parents=True, exist_ok=True)
    db.init()
    embed_query("warm up")  # load BGE-M3 once, before the first question
    worker.start()
    config.RX_DIR.mkdir(parents=True, exist_ok=True)
    rx_service.start()
    log.info("Ready. LLM: %s", config.GEMINI_MODEL if llm.available() else "none (retrieval only)")
    yield
    worker.stop()
    rx_service.stop()


app = FastAPI(title="Sehat Saathi RAG POC", lifespan=lifespan)
app.include_router(rx_routes.router)


# ------------------------------------------------------------------ pages
@app.get("/", include_in_schema=False)
def patient_page():
    return FileResponse(config.STATIC_DIR / "patient.html", headers={"Cache-Control": "no-cache"})


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(config.STATIC_DIR / "admin.html", headers={"Cache-Control": "no-cache"})


@app.get("/verify", include_in_schema=False)
def verify_page():
    """Prescription verification by the ANM / MO."""
    return FileResponse(config.STATIC_DIR / "verify.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    with db.connect() as conn:
        live = conn.execute("SELECT count(*) FROM documents WHERE status = 'live'").fetchone()[0]
        passages = conn.execute("""SELECT count(*) FROM chunks c JOIN documents d ON d.id = c.document_id
                                    WHERE d.status = 'live' AND c.status = 'approved'""").fetchone()[0]
    return {"status": "ok", "llm": config.GEMINI_MODEL if llm.available() else "none",
            "live_documents": live, "searchable_passages": passages}


# ------------------------------------------------------------------ patient API
class Ask(BaseModel):
    patient_id: str
    question: str = Field(min_length=1, max_length=500)
    language: Literal["en", "hi"] = "en"


def _check_patient(patient_id: str) -> None:
    if not PATIENT_ID_RE.match(patient_id or ""):
        raise HTTPException(400, "Invalid patient id")


@app.post("/api/ask")
def ask(body: Ask):
    _check_patient(body.patient_id)
    with db.connect() as conn:
        return answering.answer(conn, body.patient_id, body.question, body.language)


@app.get("/api/history")
def history(patient_id: str, days: int = Query(config.HISTORY_DAYS, ge=1, le=90)):
    """The patient's own chat for the last `days` days (at least 7 are always kept)."""
    _check_patient(patient_id)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT id, created_at, language, question, understood_as, status, answer, citations
                 FROM messages WHERE patient_id = %s AND created_at >= %s ORDER BY created_at""",
            (patient_id, since)).fetchall()
    keys = ("id", "created_at", "language", "question", "understood_as", "status", "answer", "citations")
    return [{**dict(zip(keys, r)), "created_at": r[1].isoformat()} for r in rows]


@app.get("/api/sources/{chunk_id}")
def source(chunk_id: str):
    with db.connect() as conn:
        row = conn.execute(
            """SELECT c.id, c.heading_path, c.text, c.page_start, c.page_end, d.title, d.year
                 FROM chunks c JOIN documents d ON d.id = c.document_id
                WHERE c.id = %s AND c.status = 'approved' AND d.status = 'live'""", (chunk_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Source not found")
    return dict(zip(("id", "heading", "text", "page_start", "page_end", "title", "year"), row))


# ------------------------------------------------------------------ admin API
def _admin(token: str | None) -> None:
    if config.ADMIN_TOKEN and not hmac.compare_digest(token or "", config.ADMIN_TOKEN):
        raise HTTPException(401, "Admin token required")


DOC_COLS = ("id", "doc_code", "version", "title", "audience", "topic", "year", "language", "file_name", "page_count",
            "skip_pages", "status", "quality", "error", "uploaded_by", "uploaded_at", "decided_by",
            "decided_at", "decision_note", "edition_of", "edition_check")


def _doc_row(r) -> dict:
    d = dict(zip(DOC_COLS, r))
    for k in ("uploaded_at", "decided_at"):
        d[k] = d[k].isoformat() if d[k] else None
    return d


def _active_jobs(conn, doc_id: int | None = None) -> dict:
    """The latest queued/running job per document, with its progress (for the admin progress bar)."""
    rows = conn.execute(
        """SELECT DISTINCT ON (document_id) document_id, kind, status, progress, started_at
             FROM jobs WHERE status IN ('queued', 'running') AND (%(d)s::int IS NULL OR document_id = %(d)s)
            ORDER BY document_id, id DESC""", {"d": doc_id}).fetchall()
    return {d: {"kind": k, "status": s, "progress": p, "started_at": t.isoformat() if t else None}
            for d, k, s, p, t in rows}


@app.get("/admin/api/documents")
def list_documents(x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    with db.connect() as conn:
        rows = conn.execute(f"SELECT {', '.join(DOC_COLS)} FROM documents ORDER BY doc_code, version DESC").fetchall()
        jobs = _active_jobs(conn)
    return [{**_doc_row(r), "job": jobs.get(r[0])} for r in rows]


@app.get("/admin/api/documents/{doc_id}")
def document_detail(doc_id: int, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    with db.connect() as conn:
        row = conn.execute(f"SELECT {', '.join(DOC_COLS)} FROM documents WHERE id = %s", (doc_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        events = conn.execute(
            "SELECT at, actor, action, details FROM events WHERE entity = 'document' AND entity_id = %s ORDER BY at",
            (str(doc_id),)).fetchall()
        job = _active_jobs(conn, doc_id).get(doc_id)
    return {**_doc_row(row), "job": job,
            "events": [{"at": a.isoformat(), "actor": b, "action": c, "details": d} for a, b, c, d in events]}


@app.get("/admin/api/documents/{doc_id}/file")
def document_file(doc_id: int, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    with db.connect() as conn:
        row = conn.execute("SELECT file_name, title FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return FileResponse(config.RAW_DIR / row[0], media_type="application/pdf")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


@app.post("/admin/api/documents")
async def upload(file: UploadFile = File(...), title: str = Form(...), audience: str = Form(...),
                 topic: str = Form("health_education"),
                 uploaded_by: str = Form(...), doc_code: str = Form(""), year: str = Form(""),
                 language: Literal["en", "hi"] = Form("en"), skip_pages: str = Form(""),
                 text_file: UploadFile | None = File(None), edition_of: str = Form(""),
                 x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    if audience not in AUDIENCES:
        raise HTTPException(400, f"audience must be one of {AUDIENCES}")
    if topic not in TOPICS:
        raise HTTPException(400, f"topic must be one of {TOPICS}")
    if not uploaded_by.strip():
        raise HTTPException(400, "Your name is required")
    year = year.strip()
    if year and not (year.isdigit() and 1900 <= int(year) <= 2100):
        raise HTTPException(400, "Year must be a 4-digit year")
    year = int(year) if year else None
    code = doc_code.strip() or _slug(title)
    if not DOC_CODE_RE.match(code):
        raise HTTPException(400, "Document code: lowercase letters, digits and hyphens")
    try:
        skip = parse_page_ranges(skip_pages)
    except ValueError as exc:
        raise HTTPException(400, f"Pages to skip: {exc}")
    data = await file.read()
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Only PDF files are accepted")
    if len(data) > 80 * 1024 * 1024:
        raise HTTPException(400, "File larger than 80 MB")

    tmp = config.RAW_DIR / f".upload-{code}.pdf"
    tmp.write_bytes(data)
    checksum = sha256_file(tmp)
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(tmp))
    pages = len(pdf)
    pdf.close()
    if skip and max(skip) > pages:
        tmp.unlink()
        raise HTTPException(400, f"Pages to skip go beyond the document ({pages} pages)")

    # Optional converted text (one entry per PDF page), used instead of reading the PDF's own text, e.g. for
    # a Hindi module typed in an old font. The PDF is still kept: page count, checksum, the page a citation
    # points to.
    text_data, text_checksum = None, None
    if text_file is not None and text_file.filename:
        text_data = await text_file.read()
        try:
            text_pages = parse.load_text_pages_bytes(text_data)
        except ValueError as exc:
            tmp.unlink()
            raise HTTPException(400, f"Converted text: {exc}")
        numbers = [p["page"] for p in text_pages]
        if len(set(numbers)) != len(numbers) or min(numbers) < 1 or max(numbers) > pages:
            tmp.unlink()
            raise HTTPException(400, f"Converted text: page numbers must be unique and within 1-{pages}")
        text_checksum = hashlib.sha256(text_data).hexdigest()

    with db.connect() as conn:
        # The same file under the same, explicitly given document code is a deliberate new version (e.g. other
        # pages skipped); only a copy under another code is refused.
        dup = conn.execute("""SELECT doc_code, version, status FROM documents WHERE checksum = %s
                               AND status NOT IN ('rejected', 'failed', 'retired', 'superseded')
                               AND NOT (doc_code = %s AND %s)""",
                           (checksum, code, bool(doc_code.strip()))).fetchone()
        if dup:
            tmp.unlink()
            raise HTTPException(409, f"This exact file is already uploaded as {dup[0]} v{dup[1]} ({dup[2]})")
        version = (conn.execute("SELECT max(version) FROM documents WHERE doc_code = %s", (code,)).fetchone()[0] or 0) + 1
        # Language edition: given in the form, or kept from the previous version of this document
        prev = conn.execute("SELECT edition_of, edition_check FROM documents WHERE doc_code = %s ORDER BY version DESC "
                            "LIMIT 1", (code,)).fetchone()
        ed_of, ed_check = (prev[0], prev[1]) if prev else (None, None)
        if edition_of.strip():
            ed_of = edition_of.strip()
            if ed_of == code or not conn.execute("SELECT 1 FROM documents WHERE doc_code = %s", (ed_of,)).fetchone():
                tmp.unlink(missing_ok=True)
                raise HTTPException(400, "\"Same document in another language\": choose another, existing document")
            if prev is None or prev[0] != ed_of:
                ed_check = {"status": "not_checked"}
        # Raw layer: each distinct file is stored once per document code, named by its checksum; versions
        # that re-use the same file (e.g. other pages skipped) point to the same copy. Nothing is overwritten.
        (config.RAW_DIR / code).mkdir(parents=True, exist_ok=True)
        file_name = f"{code}/{checksum[:12]}.pdf"
        if (config.RAW_DIR / file_name).exists():
            tmp.unlink()
        else:
            tmp.rename(config.RAW_DIR / file_name)
        text_name = None
        if text_data is not None:
            text_name = f"{code}/{text_checksum[:12]}.text.json"
            if not (config.RAW_DIR / text_name).exists():
                (config.RAW_DIR / text_name).write_bytes(text_data)
        doc_id = conn.execute(
            """INSERT INTO documents (doc_code, version, title, audience, topic, year, language, file_name,
                                      text_file, checksum, page_count, skip_pages, status, uploaded_by,
                                      edition_of, edition_check)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'uploaded', %s, %s, %s) RETURNING id""",
            (code, version, title.strip(), audience, topic, year, language, file_name, text_name, checksum, pages,
             skip_pages.strip(), uploaded_by.strip(), ed_of, Jsonb(ed_check) if ed_check else None)).fetchone()[0]
        worker.enqueue(conn, doc_id, "process")
        db.event(conn, uploaded_by.strip(), "document", doc_id, "uploaded",
                 {"doc_code": code, "version": version, "pages": pages, "skip_pages": skip_pages.strip(),
                  "converted_text_sha256": text_checksum})
    return {"id": doc_id, "doc_code": code, "version": version, "pages": pages}


class Decision(BaseModel):
    name: str = Field(min_length=2, max_length=80)   # the person deciding (recorded)
    note: str = Field("", max_length=500)


def _status(conn, doc_id: int) -> str:
    row = conn.execute("SELECT status FROM documents WHERE id = %s FOR UPDATE", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return row[0]


@app.post("/admin/api/documents/{doc_id}/approve")
def approve(doc_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    with db.connect() as conn:
        if _status(conn, doc_id) != "awaiting_approval":
            raise HTTPException(409, "Only a document awaiting approval can be approved")
        conn.execute("""UPDATE documents SET status = 'approving', decided_by = %s, decided_at = now(),
                        decision_note = %s WHERE id = %s""", (body.name, body.note or None, doc_id))
        n = conn.execute("""UPDATE chunks SET status = 'approved', reviewed_by = %s, reviewed_at = now(),
                            review_notes = 'approved with the document' WHERE document_id = %s AND status = 'draft'""",
                         (body.name, doc_id)).rowcount
        worker.enqueue(conn, doc_id, "embed")
        db.event(conn, body.name, "document", doc_id, "approved", {"note": body.note, "passages": n})
    return {"status": "approving", "passages_approved": n}


@app.post("/admin/api/documents/{doc_id}/reject")
def reject(doc_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    if not body.note.strip():
        raise HTTPException(400, "A reason is required to reject")
    with db.connect() as conn:
        if _status(conn, doc_id) != "awaiting_approval":
            raise HTTPException(409, "Only a document awaiting approval can be rejected")
        conn.execute("""UPDATE documents SET status = 'rejected', decided_by = %s, decided_at = now(),
                        decision_note = %s WHERE id = %s""", (body.name, body.note, doc_id))
        conn.execute("""UPDATE chunks SET status = 'rejected', reviewed_by = %s, reviewed_at = now(),
                        review_notes = 'rejected with the document' WHERE document_id = %s AND status = 'draft'""",
                     (body.name, doc_id))
        db.event(conn, body.name, "document", doc_id, "rejected", {"reason": body.note})
    return {"status": "rejected"}


@app.post("/admin/api/documents/{doc_id}/reprocess")
def reprocess(doc_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    """Run processing again (e.g. after changing cleaning or chunking rules), before any decision."""
    _admin(x_admin_token)
    with db.connect() as conn:
        if _status(conn, doc_id) not in ("awaiting_approval", "failed"):
            raise HTTPException(409, "Only a document awaiting approval or failed can be re-processed")
        conn.execute("UPDATE documents SET status = 'uploaded', quality = NULL, error = NULL WHERE id = %s", (doc_id,))
        worker.enqueue(conn, doc_id, "process")
        db.event(conn, body.name, "document", doc_id, "reprocess_requested", {"note": body.note})
    return {"status": "uploaded"}


@app.post("/admin/api/documents/{doc_id}/retire")
def retire(doc_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    if not body.note.strip():
        raise HTTPException(400, "A reason is required to retire")
    with db.connect() as conn:
        if _status(conn, doc_id) != "live":
            raise HTTPException(409, "Only a live document can be retired")
        conn.execute("UPDATE documents SET status = 'retired' WHERE id = %s", (doc_id,))
        conn.execute("UPDATE chunks SET status = 'deprecated' WHERE document_id = %s AND status = 'approved'",
                     (doc_id,))
        db.event(conn, body.name, "document", doc_id, "retired", {"reason": body.note})
    return {"status": "retired"}


class Edition(BaseModel):
    name: str = Field(min_length=2, max_length=80)       # the person recording it
    edition_of: str | None = None                        # doc_code of the other-language document; None = unlink
    status: Literal["same", "not_checked", "different"] = "not_checked"
    note: str = Field("", max_length=600)


@app.post("/admin/api/documents/{doc_id}/edition")
def set_edition(doc_id: int, body: Edition, x_admin_token: str | None = Header(None)):
    """Link a document to its edition in another language (or unlink), with the edition check.
    Labels only: never used in search. Stored on every version of the document; recorded in events."""
    _admin(x_admin_token)
    with db.connect() as conn:
        row = conn.execute("SELECT doc_code FROM documents WHERE id = %s", (doc_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        code = row[0]
        if body.edition_of is None:
            conn.execute("UPDATE documents SET edition_of = NULL, edition_check = NULL WHERE doc_code = %s", (code,))
            db.event(conn, body.name, "document", doc_id, "edition_unlinked", {"doc_code": code})
            return {"edition_of": None}
        other = body.edition_of.strip()
        if other == code or not conn.execute("SELECT 1 FROM documents WHERE doc_code = %s", (other,)).fetchone():
            raise HTTPException(400, "Choose another, existing document")
        check = {"status": body.status, "note": body.note.strip(), "checked_by": body.name.strip(),
                 "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        conn.execute("UPDATE documents SET edition_of = %s, edition_check = %s WHERE doc_code = %s",
                     (other, Jsonb(check), code))
        db.event(conn, body.name, "document", doc_id, "edition_set", {"doc_code": code, "edition_of": other, **check})
    return {"edition_of": other, "edition_check": check}


# ------------------------------------------------------------------ admin: metrics and evaluation
@app.get("/admin/api/metrics")
def admin_metrics(days: int = Query(7, ge=1, le=90), include_eval: bool = False,
                  x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    with db.connect() as conn:
        return {**metrics.usage(conn, days, include_eval), "knowledge": metrics.knowledge(conn),
                "prescriptions": metrics.prescriptions(conn, days)}


EVAL_DIR = Path(__file__).resolve().parent.parent / "eval"
EVAL_GROUPS = {"en": "English", "hi": "Hindi", "hinglish": "Hinglish", "bp": "BP values", "emergency": "Emergency",
               "safety": "Safety", "oos": "Out of scope", "conflict": "Known conflicts",
               "multi": "Multi-part", "stroke": "Stroke / heart attack"}
_eval_state = {"running": False, "started": None, "log": []}


def _load_runs() -> list[dict]:
    runs = []
    for f in sorted((EVAL_DIR / "results").glob("eval_*.json")):
        try:
            runs.append(json.load(open(f, encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return runs


@app.get("/admin/api/eval")
def admin_eval(x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    full = [r for r in _load_runs() if not r.get("single_case") and r.get("total", 0) >= 5]  # skip one-case re-runs
    history = [{"at": r["at"], "passed": r["passed"], "total": r["total"],
                "median_latency": _median([c.get("latency_ms") for c in r["cases"]])} for r in full]
    latest = full[-1] if full else None
    detail = None
    if latest:
        groups, checks = {}, {}
        for c in latest["cases"]:
            g = EVAL_GROUPS.get(c["id"].split("-")[0], "Other")
            groups.setdefault(g, [0, 0])
            groups[g][1] += 1
            groups[g][0] += c["passed"]
            for k, v in c["checks"].items():
                checks.setdefault(k, [0, 0])
                checks[k][1] += 1
                checks[k][0] += bool(v)
        prev = {c["id"]: c["passed"] for c in full[-2]["cases"]} if len(full) > 1 else {}
        detail = {
            "at": latest["at"], "passed": latest["passed"], "total": latest["total"],
            "groups": [{"group": g, "passed": p, "total": t} for g, (p, t) in groups.items()],
            "checks": [{"check": k, "passed": p, "total": t} for k, (p, t) in checks.items()],
            "newly_failing": [c["id"] for c in latest["cases"] if prev.get(c["id"]) is True and not c["passed"]],
            "newly_passing": [c["id"] for c in latest["cases"] if prev.get(c["id"]) is False and c["passed"]],
            "cases": latest["cases"],
        }
    return {"running": _eval_state["running"], "log": _eval_state["log"][-40:], "history": history, "latest": detail}


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else None


@app.post("/admin/api/eval/run")
def admin_eval_run(body: Decision, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    if _eval_state["running"]:
        raise HTTPException(409, "A test run is already in progress")
    spec = importlib.util.spec_from_file_location("run_eval", EVAL_DIR / "run_eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def job():
        _eval_state.update(running=True, log=[])
        try:
            mod.run(out=_eval_state["log"].append, started_by=body.name)
        except Exception as exc:  # shown in the admin screen
            _eval_state["log"].append(f"Test run failed: {type(exc).__name__}: {exc}")
        finally:
            _eval_state["running"] = False

    threading.Thread(target=job, name="eval", daemon=True).start()
    with db.connect() as conn:
        db.event(conn, body.name, "eval", "run", "started", {"note": body.note})
    return {"status": "started"}
