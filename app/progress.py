"""Job progress for the admin progress bar (added 2026-12-03).

One small JSON value per job (jobs.progress): the current stage and, where it can be counted, done/total
(pages read, OCR pages, chunks embedded). Written after each page batch or embed batch, so a document
causes only a handful of tiny updates. Works in the processing child process too (own connection).
"""
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb

from . import config
from .util import log


class Progress:
    def __init__(self, job_id: int | None):
        self.job_id = job_id
        self.stage = None
        self.stage_started = None

    def __call__(self, stage: str, done: int | None = None, total: int | None = None) -> None:
        if self.job_id is None:
            return
        now = datetime.now(timezone.utc).isoformat()
        if stage != self.stage:
            self.stage, self.stage_started = stage, now
        value = {"stage": stage, "done": done, "total": total, "stage_started_at": self.stage_started, "at": now}
        try:
            with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
                conn.execute("UPDATE jobs SET progress = %s WHERE id = %s", (Jsonb(value), self.job_id))
        except Exception as exc:  # progress is only for display; never fail the job because of it
            log.warning("progress update failed: %s", exc)
