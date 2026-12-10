"""Database schema, connection pool and audit log.

Approval is per DOCUMENT. Chunks still carry their own status and review fields (filled from the
document decision), so passage-level review can be added later without changing the schema.
"""
import psycopg
from pgvector.psycopg import register_vector
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id            SERIAL PRIMARY KEY,
    doc_code      TEXT NOT NULL,              -- stable name across versions, e.g. asha-ncd-module
    version       INT  NOT NULL,
    title         TEXT NOT NULL,
    audience      TEXT NOT NULL,              -- asha | anm | cho | mo | programme | facility
    topic         TEXT NOT NULL DEFAULT 'health_education',  -- health_education | schemes | facilities
                                              -- (a label for review and metrics; never narrows search)
    year          INT,
    language      TEXT NOT NULL DEFAULT 'en',
    file_name     TEXT NOT NULL,              -- under data/raw/: <doc_code>/<sha256[:12]>.pdf, one copy per distinct file
    text_file     TEXT,                       -- optional converted text: <doc_code>/<sha256[:12]>.text.json
    checksum      TEXT NOT NULL,
    page_count    INT,
    skip_pages    TEXT NOT NULL DEFAULT '',   -- pages left out on purpose, e.g. "1-18, 62-64"
    status        TEXT NOT NULL,              -- uploaded | processing | awaiting_approval | approving |
                                              -- live | rejected | superseded | retired | failed
    quality       JSONB,                      -- quality report shown to the approver
    error         TEXT,
    uploaded_by   TEXT,
    uploaded_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_by    TEXT,                       -- approver / rejecter (a named person)
    decided_at    TIMESTAMPTZ,
    decision_note TEXT,
    UNIQUE (doc_code, version)
);

CREATE TABLE IF NOT EXISTS chunks (
    id            TEXT PRIMARY KEY,           -- content hash: same document version + text = same id
    document_id   INT NOT NULL REFERENCES documents(id),
    seq           INT NOT NULL,
    heading_path  TEXT NOT NULL,
    text          TEXT NOT NULL,
    kind          TEXT NOT NULL,              -- text | list | table | mixed
    page_start    INT,
    page_end      INT,
    word_count    INT NOT NULL,
    metadata      JSONB NOT NULL DEFAULT '{{}}',  -- tags: condition, content_type, ...
    flags         TEXT[] NOT NULL DEFAULT '{{}}', -- quality flags; any flag keeps the chunk out of search
    status        TEXT NOT NULL,              -- draft | excluded | approved | rejected | deprecated
    reviewed_by   TEXT,                       -- today: copied from the document decision
    reviewed_at   TIMESTAMPTZ,
    review_notes  TEXT,
    embedding     vector({config.EMBEDDING_DIM}),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chunks_document_idx ON chunks (document_id);

CREATE TABLE IF NOT EXISTS jobs (
    id            SERIAL PRIMARY KEY,
    document_id   INT NOT NULL REFERENCES documents(id),
    kind          TEXT NOT NULL,              -- process | embed
    status        TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | failed
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    progress      JSONB                       -- stage, done, total: for the admin progress bar
);

-- Append-only audit trail: every upload, decision and status change.
CREATE TABLE IF NOT EXISTS events (
    id            BIGSERIAL PRIMARY KEY,
    at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor         TEXT NOT NULL,
    entity        TEXT NOT NULL,              -- document | job
    entity_id     TEXT NOT NULL,
    action        TEXT NOT NULL,
    details       JSONB NOT NULL DEFAULT '{{}}'
);

-- The patient's chat (shown in the app for at least HISTORY_DAYS days).
CREATE TABLE IF NOT EXISTS messages (
    id            BIGSERIAL PRIMARY KEY,
    patient_id    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    language      TEXT NOT NULL,
    question      TEXT NOT NULL,
    understood_as TEXT,
    status        TEXT NOT NULL,              -- ok | not_covered | fallback | emergency | bp_value
    answer        TEXT NOT NULL,
    citations     JSONB NOT NULL DEFAULT '[]',
    latency_ms    INT,
    trace         JSONB NOT NULL DEFAULT '{{}}'   -- timings, rewrite mode, top score (no patient text)
);
CREATE INDEX IF NOT EXISTS messages_patient_idx ON messages (patient_id, created_at);
"""

pool: ConnectionPool | None = None


def _configure(conn) -> None:
    register_vector(conn)


def init() -> None:
    global pool
    with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
        conn.execute(SCHEMA)
        # added 2026-12-02; existing databases get the column with the default
        conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS topic TEXT NOT NULL DEFAULT 'health_education'")
        conn.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS progress JSONB")  # added 2026-12-03
        conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS text_file TEXT")  # added 2026-12-08
        # Language editions (2026-12-08): a translation points to the document it translates (doc_code), with
        # the result of the edition check {status: same|not_checked|different, note, checked_by, checked_at}.
        conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS edition_of TEXT")
        conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS edition_check JSONB")
    pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=8, configure=_configure, open=True)


def connect():
    """A pooled connection (use as a context manager; commits on success)."""
    return pool.connection()


def event(conn, actor: str, entity: str, entity_id, action: str, details: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO events (actor, entity, entity_id, action, details) VALUES (%s, %s, %s, %s, %s)",
        (actor, entity, str(entity_id), action, Jsonb(details or {})),
    )
