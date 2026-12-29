"""Patient plan, reminders and notifications (database side). The rules are in reminders.py; sending is in fcm.py.

A clock task runs every minute (started with the backend, and again on any request to the module if it stopped):
1. works out what is due for every patient with an approved plan (reminders.due_notifications) and queues each
   notification once (rx_notifications.dedupe_key is unique, so several backend processes never send twice);
2. sends what is queued to the patient's phones, in each phone's language. Without Firebase every notification is
   recorded as "fcm_off" (nothing leaves the server); a patient without a registered phone gets "no_device".
Staff see the log on GET /rx/admin/notifications.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import sessionmaker

from . import fcm, reminders, store
from . import settings as cfg
from .reminders import IST, Due
from .schema import ensure_schema

logger = logging.getLogger("rx.notify")
TICK_SECONDS = 60
BATCH = 50
_task: asyncio.Task[None] | None = None
_wake: asyncio.Event | None = None

LINE_SQL = (
    "SELECT id, written, name, display_name, strength, kind, slots, dose_unit, days, food, notes"
    " FROM rx_lines WHERE prescription_id = :rx AND kind IN ('home', 'as_needed') ORDER BY n"
)


# ------------------------------------------------------------------ the patient's plan
async def plan(db: AsyncSession, patient_id: int) -> dict[str, Any]:
    """The approved prescription that is the patient's plan now (the newest approved one), as the app shows it."""
    rx = await store.one(
        db,
        "SELECT id, decided_at FROM rx_prescriptions WHERE patient_id = :p AND active AND status = 'verified'"
        " ORDER BY decided_at DESC LIMIT 1",
        {"p": patient_id},
    )
    chosen = await chosen_times(db, patient_id)
    if not rx:
        return {"medicines": [], "as_needed": [], "followups": [], "times": {}}
    decided = datetime.fromisoformat(rx["decided_at"]).astimezone(IST)
    start = decided.date()
    lines = await store.rows(db, LINE_SQL, {"rx": rx["id"]})
    items = [(ln["kind"], reminders.plan_item(ln, start)) for ln in lines]
    followups = await store.rows(
        db,
        "SELECT id, kind, text, days, due_date, visited FROM rx_followups"
        " WHERE prescription_id = :rx AND due_date IS NOT NULL ORDER BY due_date, id",
        {"rx": rx["id"]},
    )
    return {
        "prescription_id": rx["id"],
        "verified_on": start.isoformat(),
        "verified_at": decided.isoformat(),
        "medicines": [i for k, i in items if k == "home"],
        "as_needed": [i for k, i in items if k == "as_needed"],
        "followups": followups,
        "times": reminders.effective_times(chosen),
        "times_chosen": sorted(chosen),
    }


async def chosen_times(db: AsyncSession, patient_id: int) -> dict[str, str]:
    found = await store.rows(db, "SELECT slot, time FROM rx_reminder_times WHERE patient_id = :p", {"p": patient_id})
    return {r["slot"]: r["time"] for r in found}


async def answers_on(db: AsyncSession, patient_id: int, day: date) -> dict[tuple[int, str], dict[str, Any]]:
    found = await store.rows(
        db,
        "SELECT line_id, slot, response, later_count FROM rx_doses WHERE patient_id = :p AND day = :d",
        {"p": patient_id, "d": day},
    )
    return {(r["line_id"], r["slot"]): r for r in found}


async def today(db: AsyncSession, patient_id: int, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(IST)
    p = await plan(db, patient_id)
    return reminders.today_view(
        now, p, await chosen_times(db, patient_id), await answers_on(db, patient_id, now.date())
    )


async def record_dose(db: AsyncSession, patient_id: int, line_id: int, day: date, slot: str, response: str) -> None:
    """Save the patient's answer for one medicine at one time of day. "later" / "not taken" are counted."""
    await store.run(
        db,
        "INSERT INTO rx_doses (patient_id, line_id, day, slot, response, later_count)"
        " VALUES (:p, :l, :d, :s, :r, :c)"
        " ON CONFLICT (line_id, day, slot) DO UPDATE SET response = EXCLUDED.response, at = now(),"
        " later_count = rx_doses.later_count + EXCLUDED.later_count",
        {"p": patient_id, "l": line_id, "d": day, "s": slot, "r": response, "c": 0 if response == "taken" else 1},
    )


STALE_DEVICE_DAYS = 60  # the app registers on every start, so a phone silent this long is gone


async def forget_devices(db: AsyncSession, patient_id: int) -> int:
    """The patient was signed out everywhere (MPIN changed or reset, account off): stop notifications to their phones
    until the app signs in and registers again (Flutter test, 2026-12-29). The caller commits."""
    return await store.run(db, "DELETE FROM rx_devices WHERE patient_id = :p", {"p": patient_id})


async def carry_over_answers(db: AsyncSession, patient_id: int, rx_id: int, today: date) -> int:
    """A new prescription became the plan: today's (and last night's) answers for the same medicine at the same time of
    day move to its new line, so a dose already taken is not shown as due again (Flutter test, 2026-12-29). Same
    medicine = same name (as shown to the patient) and strength. The caller commits."""
    return await store.run(
        db,
        "INSERT INTO rx_doses (patient_id, line_id, day, slot, response, later_count, at)"
        " SELECT DISTINCT ON (n.id, d.day, d.slot) d.patient_id, n.id, d.day, d.slot, d.response, d.later_count, d.at"
        " FROM rx_doses d JOIN rx_lines o ON o.id = d.line_id"
        " JOIN rx_lines n ON n.prescription_id = :rx AND n.kind = 'home'"
        "  AND lower(COALESCE(NULLIF(n.display_name, ''), n.name, ''))"
        "    = lower(COALESCE(NULLIF(o.display_name, ''), o.name, ''))"
        "  AND lower(COALESCE(n.strength, '')) = lower(COALESCE(o.strength, ''))"
        "  AND COALESCE(n.slots ->> d.slot, '0') NOT IN ('0', '')"
        " WHERE d.patient_id = :p AND d.day >= :since AND o.prescription_id <> :rx"
        "  AND COALESCE(NULLIF(n.display_name, ''), n.name, '') <> ''"
        " ORDER BY n.id, d.day, d.slot, d.at DESC"
        " ON CONFLICT (line_id, day, slot) DO NOTHING",
        {"rx": rx_id, "p": patient_id, "since": today - timedelta(days=1)},
    )


# ------------------------------------------------------------------ queue
async def queue(db: AsyncSession, patient_id: int, due: Due) -> bool:
    """Queue a notification once (False if it was already queued or sent). The caller commits."""
    n = await store.run(
        db,
        "INSERT INTO rx_notifications (id, dedupe_key, patient_id, type, data, text_key)"
        " VALUES (:id, :k, :p, :t, CAST(:d AS JSONB), :tk) ON CONFLICT (dedupe_key) DO NOTHING",
        {
            "id": str(uuid.uuid4()),
            "k": due.key,
            "p": patient_id,
            "t": due.type,
            "d": store.js(due.data),
            "tk": due.text_key,
        },
    )
    return n > 0


async def queue_status(db: AsyncSession, rx_id: int, status: str) -> None:
    """Staff decided: tell the patient (inside the decision's transaction; sent by the clock task right after)."""
    patient_id = await store.value(db, "SELECT patient_id FROM rx_prescriptions WHERE id = :id", {"id": rx_id})
    due = reminders.status_notification(int(patient_id), rx_id, status) if patient_id is not None else None
    if due:
        await queue(db, int(patient_id), due)


async def plan_patients(db: AsyncSession) -> list[int]:
    found = await store.rows(
        db,
        "SELECT DISTINCT p.patient_id FROM rx_prescriptions p JOIN rx_patients pt ON pt.id = p.patient_id"
        " WHERE p.active AND p.status = 'verified' AND pt.active",
    )
    return [int(r["patient_id"]) for r in found]


async def taken_on(db: AsyncSession, patient_id: int, day: date) -> set[tuple[int, str, str]]:
    found = await store.rows(
        db,
        "SELECT line_id, slot FROM rx_doses WHERE patient_id = :p AND day = :d AND response = 'taken'",
        {"p": patient_id, "d": day},
    )
    return {(int(r["line_id"]), day.isoformat(), r["slot"]) for r in found}


async def queue_due(db: AsyncSession, now: datetime) -> int:
    """Queue every reminder due by `now` (each once)."""
    queued = 0
    for patient_id in await plan_patients(db):
        p = await plan(db, patient_id)
        due = reminders.due_notifications(
            now, patient_id, p, await chosen_times(db, patient_id), await taken_on(db, patient_id, now.date())
        )
        for d in due:
            queued += await queue(db, patient_id, d)
    await db.commit()
    return queued


# ------------------------------------------------------------------ sending
async def send_queued(db: AsyncSession) -> int:
    """Send up to BATCH queued notifications. Returns how many were handled."""
    claimed = await store.rows(
        db,
        "UPDATE rx_notifications SET status = 'sending' WHERE id IN (SELECT id FROM rx_notifications"
        " WHERE status = 'queued' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT :n)"
        " RETURNING id, patient_id, type, data, text_key",
        {"n": BATCH},
    )
    await db.commit()
    on = fcm.configured()
    for n in claimed:
        status, reached, error = await _deliver(db, n, on)
        await store.run(
            db,
            "UPDATE rx_notifications SET status = :s, devices = :d, error = :e, sent_at = now() WHERE id = :id",
            {"s": status, "d": reached, "e": error, "id": n["id"]},
        )
        await db.commit()
    return len(claimed)


async def _deliver(db: AsyncSession, n: dict[str, Any], on: bool) -> tuple[str, int, str | None]:
    phones = await store.rows(
        db, "SELECT token, language FROM rx_devices WHERE patient_id = :p", {"p": n["patient_id"]}
    )
    if not phones:
        return "no_device", 0, None
    if not on:
        return "fcm_off", 0, None
    due = Due(n["type"], "", n["text_key"], {k: str(v) for k, v in (n["data"] or {}).items()})
    data = {"type": n["type"], "notification_id": n["id"], **due.data}
    reached, error = 0, None
    for phone in phones:
        title, body = reminders.text(n["text_key"], phone["language"])
        try:
            await fcm.send(phone["token"], title, body, data, due.ttl, due.channel, due.tag)
            reached += 1
        except Exception as exc:  # one phone failing must not stop the others
            error = type(exc).__name__
            if fcm.token_gone(exc):
                await store.run(db, "DELETE FROM rx_devices WHERE token = :t", {"t": phone["token"]})
    return ("sent" if reached else "failed"), reached, error


# ------------------------------------------------------------------ the clock task
def start() -> None:
    """Start the clock task in this process (from the backend's lifespan and on requests to the module)."""
    global _task, _wake
    if not (cfg.enabled() and cfg.reminders_on()):
        return
    if _task is None or _task.done():
        _wake = asyncio.Event()
        _task = asyncio.create_task(_loop(), name="rx-reminders")


def wake() -> None:
    """Send now (a status notification was queued)."""
    if _wake is not None:
        _wake.set()


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
        _task = None


async def tick(now: datetime | None = None) -> None:
    async with sessionmaker()() as db:
        await ensure_schema(db)
        await store.run(
            db,
            f"DELETE FROM rx_devices WHERE updated_at < now() - interval '{STALE_DEVICE_DAYS} days'",  # noqa: S608
        )
        await queue_due(db, now or datetime.now(IST))
        while await send_queued(db) == BATCH:
            pass


async def _loop() -> None:
    async with sessionmaker()() as db:  # interrupted while sending: send again (TTL keeps a late one harmless)
        await ensure_schema(db)
        await store.run(
            db,
            "UPDATE rx_notifications SET status = CASE WHEN created_at > now() - interval '1 hour'"
            " THEN 'queued' ELSE 'failed' END, error = CASE WHEN created_at > now() - interval '1 hour'"
            " THEN error ELSE 'interrupted' END WHERE status = 'sending'",
        )
        await db.commit()
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Reminder clock failed; trying again in a minute")
        assert _wake is not None
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_wake.wait(), timeout=TICK_SECONDS)
        _wake.clear()


def answer_day_ok(day: date, now: datetime) -> bool:
    """Answers are accepted for today and yesterday (a night dose answered after midnight)."""
    return now.date() - timedelta(days=1) <= day <= now.date()
