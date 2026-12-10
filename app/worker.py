"""Background worker: runs queued jobs one at a time.

  process  parse -> clean -> chunk -> tag -> quality checks, in a child process (frees Docling memory);
           the document then waits for approval.
  embed    after approval: embed the document's approved passages, make it live, and supersede the
           previous live version of the same document.
"""
import multiprocessing
import threading
import time
from concurrent.futures import ProcessPoolExecutor

from psycopg.types.json import Jsonb

from . import db
from .embeddings import embed_passages
from .pipeline import process
from .progress import Progress
from .util import log

_stop = threading.Event()


def start() -> threading.Thread:
    with db.connect() as conn:  # jobs interrupted by a restart run again
        conn.execute("UPDATE jobs SET status = 'queued', started_at = NULL, progress = NULL WHERE status = 'running'")
    t = threading.Thread(target=_loop, name="worker", daemon=True)
    t.start()
    return t


def stop() -> None:
    _stop.set()


def enqueue(conn, document_id: int, kind: str) -> None:
    conn.execute("INSERT INTO jobs (document_id, kind) VALUES (%s, %s)", (document_id, kind))


def _claim():
    with db.connect() as conn:
        return conn.execute(
            """UPDATE jobs SET status = 'running', started_at = now(), progress = NULL
                WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY id
                            FOR UPDATE SKIP LOCKED LIMIT 1)
            RETURNING id, document_id, kind""").fetchone()


def _loop() -> None:
    while not _stop.is_set():
        job = _claim()
        if not job:
            _stop.wait(2)
            continue
        job_id, doc_id, kind = job
        try:
            if kind == "process":
                _process(doc_id, job_id)
            elif kind == "embed":
                _embed(doc_id, job_id)
            with db.connect() as conn:
                conn.execute("UPDATE jobs SET status = 'done', finished_at = now() WHERE id = %s", (job_id,))
        except Exception as exc:  # a failed job must not stop the worker
            log.exception("job %s (%s, document %s) failed", job_id, kind, doc_id)
            with db.connect() as conn:
                conn.execute("UPDATE jobs SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                             (str(exc)[:500], job_id))
                conn.execute("UPDATE documents SET status = 'failed', error = %s WHERE id = %s",
                             (f"{kind} failed: {str(exc)[:400]}", doc_id))
                db.event(conn, "system", "document", doc_id, f"{kind}_failed", {"error": str(exc)[:300]})


def _doc(conn, doc_id: int) -> dict:
    cur = conn.execute("SELECT * FROM documents WHERE id = %s", (doc_id,))
    cols = [c.name for c in cur.description]
    return dict(zip(cols, cur.fetchone()))


def _process(doc_id: int, job_id: int | None = None) -> None:
    with db.connect() as conn:
        doc = _doc(conn, doc_id)
        conn.execute("UPDATE documents SET status = 'processing', error = NULL WHERE id = %s", (doc_id,))
        db.event(conn, "system", "document", doc_id, "processing_started")
    started = time.time()
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        out = pool.submit(process.run, doc, job_id).result()
    records, report = out["records"], out["report"]
    Progress(job_id)("save")
    with db.connect() as conn:
        conn.execute("DELETE FROM chunks WHERE document_id = %s AND status IN ('draft', 'excluded')", (doc_id,))
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO chunks (id, document_id, seq, heading_path, text, kind, page_start, page_end,
                                       word_count, metadata, flags, status)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO NOTHING""",
                [(r["id"], doc_id, r["seq"], r["heading_path"], r["text"], r["kind"], r["page_start"],
                  r["page_end"], r["word_count"], Jsonb(r["metadata"]), r["flags"],
                  "excluded" if r["flags"] else "draft") for r in records])
        conn.execute("UPDATE documents SET status = 'awaiting_approval', quality = %s WHERE id = %s",
                     (Jsonb(report), doc_id))
        db.event(conn, "system", "document", doc_id, "processed", {
            "passages": report["passages_total"], "excluded": report["passages_excluded"],
            "seconds": round(time.time() - started)})


def _embed(doc_id: int, job_id: int | None = None) -> None:
    progress = Progress(job_id)
    with db.connect() as conn:
        rows = conn.execute("""SELECT id, text FROM chunks WHERE document_id = %s AND status = 'approved'
                                  AND embedding IS NULL ORDER BY seq""", (doc_id,)).fetchall()
    progress("embed", 0, len(rows))
    for i in range(0, len(rows), 64):
        batch = rows[i:i + 64]
        vectors = embed_passages([t for _, t in batch])
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.executemany("UPDATE chunks SET embedding = %s WHERE id = %s",
                                [(v, cid) for v, (cid, _) in zip(vectors, batch)])
        log.info("[embed] document %s: %d/%d chunks", doc_id, min(i + 64, len(rows)), len(rows))
        progress("embed", min(i + 64, len(rows)), len(rows))
    with db.connect() as conn:
        doc = _doc(conn, doc_id)
        old = conn.execute("""SELECT id FROM documents WHERE doc_code = %s AND id <> %s AND status = 'live'""",
                           (doc["doc_code"], doc_id)).fetchall()
        for (old_id,) in old:  # the new version takes over only now, once approved and embedded
            conn.execute("UPDATE documents SET status = 'superseded' WHERE id = %s", (old_id,))
            conn.execute("UPDATE chunks SET status = 'deprecated' WHERE document_id = %s AND status = 'approved'",
                         (old_id,))
            db.event(conn, "system", "document", old_id, "superseded", {"by_document": doc_id})
        conn.execute("UPDATE documents SET status = 'live' WHERE id = %s", (doc_id,))
        db.event(conn, "system", "document", doc_id, "live", {"passages_embedded": len(rows)})
