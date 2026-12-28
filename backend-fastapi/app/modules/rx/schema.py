"""The prescription module's own tables (all named rx_*).

They are created by the module itself (CREATE ... IF NOT EXISTS, safe to run again) the first time it is used with
RX_ENABLED=true, not by an Alembic migration: the module is kept apart from the existing schema, whose migration
chain must keep matching the NestJS database (tests/integration/test_alembic_baseline.py). Removing the module =
dropping these tables. Nothing here references the existing tables.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

STATEMENTS = (
    # Staff who sign in to the review screen. Passwords only as bcrypt hashes.
    """CREATE TABLE IF NOT EXISTS rx_staff (
        id              BIGSERIAL PRIMARY KEY,
        login           TEXT NOT NULL UNIQUE,               -- lower case, what the person types to sign in
        name            TEXT NOT NULL,                      -- shown as "approved by"
        role            TEXT NOT NULL,                      -- hcp | admin
        password_hash   TEXT NOT NULL,
        active          BOOLEAN NOT NULL DEFAULT true,
        failed_logins   INT NOT NULL DEFAULT 0,
        locked_until    TIMESTAMPTZ,
        token_version   INT NOT NULL DEFAULT 1,             -- +1 signs the person out everywhere
        created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
        created_by      TEXT
    )""",
    # Patients: they sign up in the app with their mobile number and an MPIN (bcrypt hash only), 2026-12-28.
    """CREATE TABLE IF NOT EXISTS rx_patients (
        id              BIGSERIAL PRIMARY KEY,
        code            TEXT UNIQUE,                        -- optional pilot code (unused since 2026-12-28)
        name            TEXT NOT NULL,                      -- shown to staff only; never sent to the AI
        phone           TEXT,                               -- 10-digit mobile number, unique (index below)
        mpin_hash       TEXT,
        active          BOOLEAN NOT NULL DEFAULT true,
        failed_logins   INT NOT NULL DEFAULT 0,
        locked_until    TIMESTAMPTZ,
        token_version   INT NOT NULL DEFAULT 1,             -- +1 signs the patient out everywhere
        last_login_at   TIMESTAMPTZ,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
        created_by      TEXT                                -- "self" when the patient signed up
    )""",
    # Databases made before 2026-12-28 (patients added by staff with an upload link): add the sign-in columns. The
    # old link columns stay, unused, so nothing is deleted.
    "ALTER TABLE rx_patients ALTER COLUMN code DROP NOT NULL",
    """ALTER TABLE rx_patients ADD COLUMN IF NOT EXISTS phone TEXT, ADD COLUMN IF NOT EXISTS mpin_hash TEXT,
        ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT true,
        ADD COLUMN IF NOT EXISTS failed_logins INT NOT NULL DEFAULT 0,
        ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS token_version INT NOT NULL DEFAULT 1,
        ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ""",
    "CREATE UNIQUE INDEX IF NOT EXISTS rx_patients_phone_idx ON rx_patients (phone)",
    """CREATE TABLE IF NOT EXISTS rx_prescriptions (
        id              BIGSERIAL PRIMARY KEY,
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        uploaded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
        uploaded_via    TEXT NOT NULL,                      -- link | staff
        uploaded_by     TEXT,                               -- staff login when uploaded by staff
        status          TEXT NOT NULL,                      -- uploaded | masking | reading | awaiting_verification |
                                                            -- not_sent | verified | rejected |
                                                            -- clearer_photo_requested | failed
        original        BYTEA NOT NULL,                     -- never sent anywhere
        masked          BYTEA,                              -- the only copy the AI sees
        hidden          JSONB,                              -- areas hidden from the AI, fractions of the original
        quality         JSONB,
        mask            JSONB,                              -- gateway report (what was done; never OCR text)
        reading         JSONB,                              -- date, diagnosis as written, other notes, model, time
        error           TEXT,
        condition       TEXT,                               -- htn | dm | both | neither | not_known
        decided_by      TEXT,
        decided_at      TIMESTAMPTZ,
        decision_note   TEXT,
        active          BOOLEAN NOT NULL DEFAULT false      -- the verified plan (one per patient)
    )""",
    "CREATE INDEX IF NOT EXISTS rx_prescriptions_status_idx ON rx_prescriptions (status, uploaded_at)",
    "CREATE INDEX IF NOT EXISTS rx_prescriptions_patient_idx ON rx_prescriptions (patient_id, uploaded_at)",
    """CREATE TABLE IF NOT EXISTS rx_lines (
        id              BIGSERIAL PRIMARY KEY,
        prescription_id BIGINT NOT NULL REFERENCES rx_prescriptions(id),
        n               INT NOT NULL,
        source          TEXT NOT NULL DEFAULT 'ai',         -- ai | anm (typed by staff)
        written         TEXT NOT NULL,                      -- exactly as written on the card
        name            TEXT,                               -- as written, never expanded (Dr. Garima's rule)
        suggested_name  TEXT,                               -- AI suggestion for a short form; never applied by itself
        display_name    TEXT,                               -- full name, only if staff accepted or typed it
        form            TEXT,
        strength        TEXT,
        line_status     TEXT,                               -- new | already_on | crossed_out (from the reading)
        kind            TEXT NOT NULL,                      -- home | as_needed | history | clinic | anm_sets |
                                                            -- crossed_out | removed
        slots           JSONB NOT NULL DEFAULT '{}',        -- amount per time of day: morning, afternoon, night, any
        dose_unit       TEXT,
        days            INT,
        food            TEXT,
        notes           JSONB NOT NULL DEFAULT '[]',
        flags           JSONB NOT NULL DEFAULT '[]',        -- why the line needs attention
        ai              JSONB,                              -- the AI's own schedule (cross-check)
        confidence      TEXT,                               -- confident | flagged
        score           INT,                                -- confidence in the name, 0-100
        as_read         JSONB,                              -- the fields as read, check result, box on the photo
        checked         BOOLEAN NOT NULL DEFAULT false,
        checked_by      TEXT,
        checked_at      TIMESTAMPTZ,
        ai_name         TEXT,                               -- the AI's name, kept when staff correct it
        name_corrected_by TEXT,
        name_corrected_at TIMESTAMPTZ
    )""",
    "CREATE INDEX IF NOT EXISTS rx_lines_rx_idx ON rx_lines (prescription_id, n)",
    """CREATE TABLE IF NOT EXISTS rx_followups (
        id              BIGSERIAL PRIMARY KEY,
        prescription_id BIGINT NOT NULL REFERENCES rx_prescriptions(id),
        kind            TEXT NOT NULL,                      -- visit | test
        text            TEXT NOT NULL,                      -- as written ("Review after 1 month with reports")
        days            INT,                                -- after approval; null = no reminder
        due_date        DATE,                               -- set at approval
        box             JSONB                               -- where it is written on the photo
    )""",
    """CREATE TABLE IF NOT EXISTS rx_masking_reports (
        id              BIGSERIAL PRIMARY KEY,
        prescription_id BIGINT NOT NULL REFERENCES rx_prescriptions(id),
        reported_by     TEXT NOT NULL,
        at              TIMESTAMPTZ NOT NULL DEFAULT now(),
        note            TEXT
    )""",
    # Append-only audit trail: sign-ins, uploads, edits, decisions, link and account changes.
    """CREATE TABLE IF NOT EXISTS rx_events (
        id              BIGSERIAL PRIMARY KEY,
        at              TIMESTAMPTZ NOT NULL DEFAULT now(),
        actor           TEXT NOT NULL,
        entity          TEXT NOT NULL,                      -- prescription | patient | staff | auth
        entity_id       TEXT NOT NULL,
        action          TEXT NOT NULL,
        details         JSONB NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX IF NOT EXISTS rx_events_entity_idx ON rx_events (entity, entity_id, at)",
    # Reminders (2026-12-28): all notifications are sent by the server through Firebase (FCM).
    """CREATE TABLE IF NOT EXISTS rx_reminder_times (    -- the clock times the patient chose (else defaults)
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        slot            TEXT NOT NULL,                      -- morning | afternoon | night | any
        time            TEXT NOT NULL,                      -- HH:MM, India time
        PRIMARY KEY (patient_id, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS rx_doses (             -- the patient's answer to a reminder, per medicine
        id              BIGSERIAL PRIMARY KEY,
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        line_id         BIGINT NOT NULL REFERENCES rx_lines(id),
        day             DATE NOT NULL,
        slot            TEXT NOT NULL,
        response        TEXT NOT NULL,                      -- taken | not_taken | later
        later_count     INT NOT NULL DEFAULT 0,
        at              TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (line_id, day, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS rx_answers (           -- answers already applied, so a repeat changes nothing
        notification_id TEXT PRIMARY KEY,
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        at              TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS rx_devices (           -- phones registered for notifications (FCM tokens)
        token           TEXT PRIMARY KEY,                   -- one patient at a time (a shared phone moves)
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        platform        TEXT NOT NULL DEFAULT 'android',
        language        TEXT NOT NULL DEFAULT 'hi',         -- hi | en: the language of the notification text
        app_version     TEXT,
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS rx_devices_patient_idx ON rx_devices (patient_id)",
    """CREATE TABLE IF NOT EXISTS rx_notifications (     -- every notification worked out by the server
        id              TEXT PRIMARY KEY,                   -- notification_id sent to the phone
        dedupe_key      TEXT NOT NULL UNIQUE,               -- e.g. dose:12:2027-01-16:morning:1 (sent once)
        patient_id      BIGINT NOT NULL REFERENCES rx_patients(id),
        type            TEXT NOT NULL,                      -- DOSE | VISIT | VISIT_CHECK | TEST | RX_STATUS
        data            JSONB NOT NULL,                     -- the FCM data fields (IDs only, no medicine names)
        text_key        TEXT NOT NULL,                      -- e.g. dose_morning; the text is per phone language
        status          TEXT NOT NULL DEFAULT 'queued',     -- queued | sending | sent | no_device | fcm_off | failed
        devices         INT NOT NULL DEFAULT 0,             -- phones it reached
        error           TEXT,                               -- error class only (never a token)
        created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
        sent_at         TIMESTAMPTZ
    )""",
    "CREATE INDEX IF NOT EXISTS rx_notifications_patient_idx ON rx_notifications (patient_id, created_at)",
    "CREATE INDEX IF NOT EXISTS rx_notifications_queued_idx ON rx_notifications (status) WHERE status = 'queued'",
    # Two staff roles (2026-12-28): the former ANM and MO roles become HCP (health care provider).
    "UPDATE rx_staff SET role = 'hcp' WHERE role IN ('anm', 'mo')",
    # One sign-in for the whole app (2026-12-28): the profile lives in the backend's mobile_users row linked here.
    "ALTER TABLE rx_patients ADD COLUMN IF NOT EXISTS mobile_user_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS rx_patients_mobile_user_idx ON rx_patients (mobile_user_id)",
    """ALTER TABLE rx_followups ADD COLUMN IF NOT EXISTS visited BOOLEAN,
        ADD COLUMN IF NOT EXISTS visited_at TIMESTAMPTZ""",
)

_ready = False
_lock = asyncio.Lock()


async def ensure_schema(db: AsyncSession) -> None:
    """Create the tables once per process (cheap to call before every request)."""
    global _ready
    if _ready:
        return
    async with _lock:
        if _ready:
            return
        for statement in STATEMENTS:  # one statement per call: asyncpg prepares each one
            await db.execute(text(statement))
        await db.commit()
        _ready = True
