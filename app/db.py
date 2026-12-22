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

-- Prescriptions (2026-12-17): photo -> privacy gateway -> AI reading -> rules -> ANM/MO verification -> reminders.
CREATE TABLE IF NOT EXISTS prescriptions (
    id            SERIAL PRIMARY KEY,
    patient_id    TEXT NOT NULL,
    uploaded_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    status        TEXT NOT NULL,              -- uploaded | masking | reading | awaiting_verification |
                                              -- not_sent (masking not sure: the ANM/MO types the lines) |
                                              -- verified | rejected | clearer_photo_requested | failed
    quality       JSONB,                      -- photo quality measures
    mask          JSONB,                      -- privacy gateway report (what was done; never OCR text)
    reading       JSONB,                      -- AI reading: date, diagnosis as written, other notes, model, time
    error         TEXT,
    condition     TEXT,                       -- confirmed by the ANM/MO: htn | dm | both | neither | not_known
    decided_by    TEXT,
    decided_at    TIMESTAMPTZ,
    decision_note TEXT,
    active        BOOLEAN NOT NULL DEFAULT false   -- the verified plan the reminders follow (one per patient)
);
CREATE INDEX IF NOT EXISTS prescriptions_patient_idx ON prescriptions (patient_id, uploaded_at);

CREATE TABLE IF NOT EXISTS rx_lines (
    id             SERIAL PRIMARY KEY,
    prescription_id INT NOT NULL REFERENCES prescriptions(id),
    n              INT NOT NULL,
    source         TEXT NOT NULL DEFAULT 'ai',     -- ai | anm (typed by the ANM/MO)
    written        TEXT NOT NULL,                  -- exactly as written on the card
    name           TEXT,                           -- as written, never expanded (Dr. Garima's rule)
    suggested_name TEXT,                           -- AI suggestion for a short form; never applied by itself
    display_name   TEXT,                           -- full name, only if the ANM/MO accepted or typed it
    form           TEXT,
    strength       TEXT,
    line_status    TEXT,                           -- new | already_on | crossed_out (from the reading)
    kind           TEXT NOT NULL,                  -- home | as_needed | history | clinic | anm_sets | crossed_out | removed
    slots          JSONB NOT NULL DEFAULT '{{}}',  -- amount per time of day: morning, afternoon, night, or any (patient picks)
    dose_unit      TEXT,
    days           INT,
    food           TEXT,
    notes          JSONB NOT NULL DEFAULT '[]',
    flags          JSONB NOT NULL DEFAULT '[]',    -- why the line needs the ANM/MO's attention
    ai             JSONB,                          -- the AI's own schedule (cross-check)
    confidence     TEXT,                           -- confident | flagged
    checked        BOOLEAN NOT NULL DEFAULT false,
    checked_by     TEXT,
    checked_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS rx_lines_rx_idx ON rx_lines (prescription_id, n);

CREATE TABLE IF NOT EXISTS rx_followups (
    id             SERIAL PRIMARY KEY,
    prescription_id INT NOT NULL REFERENCES prescriptions(id),
    kind           TEXT NOT NULL,                  -- visit | test
    text           TEXT NOT NULL,                  -- as written ("Review after 1 month with reports")
    days           INT,                            -- after verification; null = the ANM/MO sets the date
    due_date       DATE,                           -- set at verification
    visited        BOOLEAN                         -- the patient's answer to "Did you go?"
);

CREATE TABLE IF NOT EXISTS masking_reports (     -- "Report masking problem" (ANM/MO), counted for the rules
    id             SERIAL PRIMARY KEY,
    prescription_id INT NOT NULL REFERENCES prescriptions(id),
    reported_by    TEXT NOT NULL,
    at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    note           TEXT
);

CREATE TABLE IF NOT EXISTS reminder_times (       -- the clock times the patient chose
    patient_id     TEXT NOT NULL,
    slot           TEXT NOT NULL,                  -- morning | afternoon | night | any
    time           TEXT NOT NULL,                  -- HH:MM
    PRIMARY KEY (patient_id, slot)
);

CREATE TABLE IF NOT EXISTS doses (                -- the patient's answer to each reminder
    id             BIGSERIAL PRIMARY KEY,
    patient_id     TEXT NOT NULL,
    line_id        INT NOT NULL REFERENCES rx_lines(id),
    day            DATE NOT NULL,
    slot           TEXT NOT NULL,
    response       TEXT NOT NULL,                  -- taken | not_taken | later
    later_count    INT NOT NULL DEFAULT 0,         -- "Later" / "Not taken": up to 3 more reminders, 1 hour apart
    at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (line_id, day, slot)
);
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
        # Correcting the AI's reading of a medicine name (2026-12-21): the AI's original is kept in ai_name the
        # first time the ANM/MO changes name; who and when are recorded (a running measure of reading accuracy).
        conn.execute("""ALTER TABLE rx_lines ADD COLUMN IF NOT EXISTS ai_name TEXT,
                                             ADD COLUMN IF NOT EXISTS name_corrected_by TEXT,
                                             ADD COLUMN IF NOT EXISTS name_corrected_at TIMESTAMPTZ""")
        # Quick review (2026-12-21): confidence of the name (0-100, read.confidence) and the fields as read
        # ({"strength", "pattern", "frequency", "duration", "food", "check": {...}}): null = not written on the card,
        # so the review screen shows only what the card has.
        conn.execute("""ALTER TABLE rx_lines ADD COLUMN IF NOT EXISTS score INT,
                                             ADD COLUMN IF NOT EXISTS as_read JSONB""")
        # Review screen (2026-12-22): where a visit / test note is written on the photo (normalised 0-1000 boxes)
        conn.execute("ALTER TABLE rx_followups ADD COLUMN IF NOT EXISTS box JSONB")
    pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=8, configure=_configure, open=True)


def connect():
    """A pooled connection (use as a context manager; commits on success)."""
    return pool.connection()


def event(conn, actor: str, entity: str, entity_id, action: str, details: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO events (actor, entity, entity_id, action, details) VALUES (%s, %s, %s, %s, %s)",
        (actor, entity, str(entity_id), action, Jsonb(details or {})),
    )
