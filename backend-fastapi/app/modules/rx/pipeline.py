"""Prescription flow: photo -> privacy gateway -> AI reading -> rules -> waits for the ANM/MO.

  upload (quality check; a bad photo is not stored, the patient is asked to retake it)
    -> uploaded -> masking -> reading -> awaiting_verification
                          \\-> not_sent (the gateway is not sure: nothing goes to the AI; staff type the lines;
                                      also when the AI reading fails: no key, key expired, AI down)
Only the masked copy ever reaches the AI; the original stays in the database for staff.

One background task per process works through the queue, one prescription at a time. The slow steps (OCR masking,
the two Gemini readings) run in a worker thread so the server keeps answering. A prescription left half-done by a
restart is picked up again. The task starts with the first request to the module.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import sessionmaker

from . import read, rules, store
from .privacy import photo

log = logging.getLogger("rx")

_task: asyncio.Task[None] | None = None
_wake: asyncio.Event | None = None

TEST_HINT = re.compile(
    r"report|hba1c|fbg|ppbg|rbs|sugar|kft|rft|lft|cbc|lipid|profile|panel|renal|electrolyte|thyroid|tsh|"
    r"urine|ecg|x-?ray|test|investigation",
    re.I,
)


# ------------------------------------------------------------------ upload
async def upload(
    db: AsyncSession, patient_id: int, data: bytes, via: str, by: str | None, actor: str
) -> dict[str, Any]:
    """Quality check first: a bad photo is not stored, the app asks for a retake."""
    q = await asyncio.to_thread(_quality, data)
    if not q["ok"]:
        await store.event(db, actor, "patient", patient_id, "upload_retake", {"problems": q["problems"]})
        await db.commit()
        return {"status": "retake", "problems": q["problems"]}
    rx_id = await store.value(
        db,
        "INSERT INTO rx_prescriptions (patient_id, uploaded_via, uploaded_by, status, original, quality)"
        " VALUES (:p, :via, :by, 'uploaded', :data, CAST(:q AS JSONB)) RETURNING id",
        {"p": patient_id, "via": via, "by": by, "data": data, "q": store.js(q["measures"])},
    )
    await store.event(db, actor, "prescription", rx_id, "uploaded", {"via": via, "patient": patient_id})
    await db.commit()
    wake()
    return {"status": "uploaded", "id": rx_id}


def _quality(data: bytes) -> dict[str, Any]:
    return photo.quality(photo.decode(data))


# ------------------------------------------------------------------ background task
def ensure_worker() -> None:
    """Start the queue task in this process if it is not running (called on every request to the module)."""
    global _task, _wake
    if _task is None or _task.done():
        _wake = asyncio.Event()
        _task = asyncio.create_task(_loop(), name="rx-worker")


def wake() -> None:
    if _wake is not None:
        _wake.set()


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
        _task = None


async def _loop() -> None:
    async with sessionmaker()() as db:  # interrupted by a restart: start again
        await store.run(db, "UPDATE rx_prescriptions SET status = 'uploaded' WHERE status IN ('masking', 'reading')")
        await db.commit()
    while True:
        rx_id = None
        try:
            async with sessionmaker()() as db:
                rx_id = await store.value(
                    db,
                    "UPDATE rx_prescriptions SET status = 'masking' WHERE id = (SELECT id FROM rx_prescriptions"
                    " WHERE status = 'uploaded' ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id",
                )
                await db.commit()
            if rx_id is None:
                assert _wake is not None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(_wake.wait(), timeout=5)
                _wake.clear()
                continue
            await process(rx_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the worker must keep going
            log.exception("prescription %s failed", rx_id)
            if rx_id is not None:
                async with sessionmaker()() as db:
                    await store.run(
                        db,
                        "UPDATE rx_prescriptions SET status = 'failed', error = :e WHERE id = :id",
                        {"e": type(exc).__name__, "id": rx_id},
                    )
                    await store.event(db, "system", "prescription", rx_id, "failed", {"error": type(exc).__name__})
                    await db.commit()
            await asyncio.sleep(2)


# ------------------------------------------------------------------ processing one prescription
COMMON_NAME_WORDS = {"devi", "kumar", "kumari", "singh", "bano", "begum"}  # too common to mean this patient alone


def known_from(name: str | None, phone: str | None, abha: str | None) -> tuple[str, ...]:
    """The patient's own details for the privacy gateway: full name, each name word of 4+ letters (except very common
    ones), mobile number and ABHA number. Used only on this server, to find and check what to hide."""
    out: list[str] = []
    full = " ".join((name or "").split())
    if full:
        out.append(full)
        out += [w for w in full.split() if len(w) >= 4 and w.lower() not in COMMON_NAME_WORDS]
    for v in (phone, abha):
        digits = "".join(ch for ch in (v or "") if ch.isdigit())
        if len(digits) >= 10:
            out.append(digits)
    return tuple(dict.fromkeys(out))


async def known_details(db: AsyncSession, rx_id: int) -> tuple[str, ...]:
    row = await store.one(
        db,
        "SELECT pt.name, pt.phone, mu.abha_number FROM rx_prescriptions p JOIN rx_patients pt ON pt.id = p.patient_id"
        " LEFT JOIN mobile_users mu ON mu.id = pt.mobile_user_id WHERE p.id = :id",
        {"id": rx_id},
    )
    return known_from(row["name"], row["phone"], row["abha_number"]) if row else ()


async def process(rx_id: int) -> None:
    async with sessionmaker()() as db:
        original = await store.value(db, "SELECT original FROM rx_prescriptions WHERE id = :id", {"id": rx_id})
        known = await known_details(db, rx_id)  # the patient's own name, phone, ABHA: matched on this server only
    res = await asyncio.to_thread(photo.mask, bytes(original), known)
    report = res["report"]
    masked: bytes | None = res["image"] if res["decision"] == "send" else None
    hidden = await asyncio.to_thread(hidden_areas, bytes(original), masked) if masked else []
    async with sessionmaker()() as db:
        await store.run(
            db,
            "UPDATE rx_prescriptions SET mask = CAST(:m AS JSONB), masked = :img, hidden = CAST(:h AS JSONB),"
            " status = :s WHERE id = :id",
            {
                "m": store.js(report),
                "img": masked,
                "h": store.js(hidden),
                "s": "reading" if masked else "not_sent",
                "id": rx_id,
            },
        )
        await store.event(
            db,
            "system",
            "prescription",
            rx_id,
            "masked",
            {"decision": res["decision"], "method": report.get("method"), "reasons": report.get("reasons")},
        )
        await db.commit()
    if masked is None:
        return
    try:
        found = await asyncio.to_thread(_read_all, masked)  # only the masked copy is sent
    except Exception as exc:  # no key, expired key, AI down: staff type the lines instead (Flutter test, 2026-12-29)
        log.warning("prescription %s: reading failed (%s); sent to staff to type in", rx_id, type(exc).__name__)
        async with sessionmaker()() as db:
            await store.run(
                db,
                "UPDATE rx_prescriptions SET status = 'not_sent', error = :e WHERE id = :id",
                {"e": f"reading_failed: {type(exc).__name__}", "id": rx_id},
            )
            await store.event(db, "system", "prescription", rx_id, "reading_failed", {"error": type(exc).__name__})
            await db.commit()
        return
    reading, ai_lines, names = found["reading"], found["ai_lines"], found["names"]
    meds = reading.get("medicines") or []
    async with sessionmaker()() as db:
        for i, m in enumerate(meds, 1):
            ai: dict[str, Any] | None = None if ai_lines is None else next((x for x in ai_lines if x.get("n") == i), {})
            line = build_line(m.get("written") or "", m.get("form") or "tablet", m.get("status"), ai=ai, fields=m)
            as_read: dict[str, Any] = {
                f: m.get(f) for f in ("strength", "pattern", "frequency", "timing", "duration", "food", "as_needed")
            }
            as_read["check"] = m.get("check")
            as_read["box"] = photo_box(m.get("box_2d"), report)
            as_read["in_medicine_list"] = (m.get("catalogue") or {}).get("found")
            await insert_line(
                db,
                rx_id,
                i,
                "ai",
                m.get("name"),
                names.get(i),
                m.get("strength"),
                m.get("status"),
                line,
                score=m.get("score"),
                as_read=as_read,
            )
        for o in reading.get("other") or []:
            await add_followup_from_text(
                db, rx_id, o.get("type"), o.get("text") or "", box=photo_box(o.get("box_2d"), report)
            )
        keep = {k: reading.get(k) for k in ("date_on_card", "diagnosis", "other", "_meta")}
        await store.run(
            db,
            "UPDATE rx_prescriptions SET status = 'awaiting_verification', reading = CAST(:r AS JSONB) WHERE id = :id",
            {"r": store.js(keep), "id": rx_id},
        )
        meta = reading.get("_meta") or {}
        await store.event(
            db,
            "system",
            "prescription",
            rx_id,
            "read",
            {"lines": len(meds), "model": meta.get("model"), "seconds": meta.get("seconds")},
        )
        await db.commit()


def _read_all(masked: bytes) -> dict[str, Any]:
    """The two readings, then the AI's own schedule (cross-check) and name suggestions. Runs in a worker thread."""
    reading = read.read(masked)
    written = [m.get("written") or "" for m in reading.get("medicines") or []]
    ai_lines: list[dict[str, Any]] | None
    try:
        ai_lines = read.interpret(written)
    except Exception as exc:
        log.warning("AI cross-check failed (%s); lines are flagged", type(exc).__name__)
        ai_lines = None
    try:
        names = {x.get("n"): x.get("suggested_name") for x in read.suggest(written)}
    except Exception:
        names = {}
    return {"reading": reading, "ai_lines": ai_lines, "names": names}


# ------------------------------------------------------------------ lines and follow-ups
def build_line(
    written: str,
    form: str,
    line_status: str | None,
    ai: dict[str, Any] | None = None,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fixed rules (+ the AI's cross-check when given) -> schedule, flags and confidence. fields = the reader's own
    fields for the line (pattern, frequency, amount, duration ...), used when the written text does not say."""
    rl: dict[str, Any]
    if line_status == "already_on" and "continue" not in written.lower():
        rl = {"kind": "history", "slots": {}, "dose_unit": None, "days": None, "food": None, "flags": [], "notes": []}
    elif line_status == "crossed_out":
        rl = {
            "kind": "crossed_out",
            "slots": {},
            "dose_unit": None,
            "days": None,
            "food": None,
            "flags": [],
            "notes": [],
        }
    else:
        rl = rules.rules(written, form, fields)
    flags = list(rl.get("flags", []))
    if ai is None:
        flags.append("AI cross-check not available")
    elif ai:
        flags += rules.compare(ai, rl) + [f"AI: {u}" for u in (ai.get("unclear") or [])]
    return {
        "kind": rl["kind"],
        "slots": rl.get("slots") or {},
        "dose_unit": rl.get("dose_unit"),
        "days": rl.get("days"),
        "food": rl.get("food"),
        "notes": rl.get("notes", []),
        "flags": flags,
        "ai": ai or None,
        "form": form,
        "confidence": "flagged" if flags else "confident",
        "written": written,
    }


async def insert_line(
    db: AsyncSession,
    rx_id: int,
    n: int,
    source: str,
    name: str | None,
    suggested: str | None,
    strength: str | None,
    line_status: str | None,
    ln: dict[str, Any],
    score: int | None = None,
    as_read: dict[str, Any] | None = None,
) -> int:
    line_id = await store.value(
        db,
        "INSERT INTO rx_lines (prescription_id, n, source, written, name, suggested_name, form, strength, line_status,"
        " kind, slots, dose_unit, days, food, notes, flags, ai, confidence, score, as_read) VALUES (:rx, :n, :source,"
        " :written, :name, :suggested, :form, :strength, :status, :kind, CAST(:slots AS JSONB), :unit, :days, :food,"
        " CAST(:notes AS JSONB), CAST(:flags AS JSONB), CAST(:ai AS JSONB), :conf, :score, CAST(:as_read AS JSONB))"
        " RETURNING id",
        {
            "rx": rx_id,
            "n": n,
            "source": source,
            "written": ln["written"],
            "name": name,
            "suggested": suggested if suggested and suggested != name else None,
            "form": ln["form"],
            "strength": strength,
            "status": line_status,
            "kind": ln["kind"],
            "slots": store.js(ln["slots"]),
            "unit": ln["dose_unit"],
            "days": ln["days"],
            "food": ln["food"],
            "notes": store.js(ln["notes"]),
            "flags": store.js(ln["flags"]),
            "ai": store.js(ln["ai"]) if ln["ai"] else None,
            "conf": ln["confidence"],
            "score": score,
            "as_read": store.js(as_read) if as_read is not None else None,
        },
    )
    return int(line_id)


async def add_line(db: AsyncSession, rx_id: int, written: str, form: str, by: str) -> int:
    """A line typed by staff (missed by the AI, or a photo that was not sent)."""
    n = await store.value(db, "SELECT coalesce(max(n), 0) + 1 FROM rx_lines WHERE prescription_id = :rx", {"rx": rx_id})
    line_id = await insert_line(
        db, rx_id, int(n), "anm", None, None, None, "new", build_line(written, form, "new", ai={})
    )
    await store.event(db, by, "prescription", rx_id, "line_added", {"line": n})
    return line_id


async def add_followup_from_text(
    db: AsyncSession, rx_id: int, kind: str | None, text: str, box: list[float] | None = None
) -> None:
    """A follow-up becomes a visit reminder; a review "with reports" also gets a test reminder about 5 days before
    the visit. Tests without a follow-up get no reminder of their own."""
    if kind != "follow_up" or not text.strip():
        return
    days = rules.follow_up(text)
    sql = (
        "INSERT INTO rx_followups (prescription_id, kind, text, days, box)"
        " VALUES (:rx, :kind, :text, :days, CAST(:box AS JSONB))"
    )
    box_js = store.js(box) if box else None
    await store.run(db, sql, {"rx": rx_id, "kind": "visit", "text": text, "days": days, "box": box_js})
    if TEST_HINT.search(text):
        test_days = max(days - 5, 1) if days else None
        await store.run(db, sql, {"rx": rx_id, "kind": "test", "text": text, "days": test_days, "box": box_js})


# ------------------------------------------------------------------ geometry for the review screen
def photo_box(box: Any, mask_report: dict[str, Any]) -> list[float] | None:
    """The reader's box_2d [ymin, xmin, ymax, xmax] (0-1000, on the masked copy) -> the same box on the original
    photo, as fractions 0-1. A copy cropped below Rx starts lower on the photo (mask report "crop_top")."""
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int | float) for v in box)):
        return None
    y0, x0, y1, x1 = (max(0.0, min(1000.0, float(v))) / 1000 for v in box)
    if y1 <= y0 or x1 <= x0:
        return None
    top = float((mask_report or {}).get("crop_top") or 0)
    return [round(top + y0 * (1 - top), 4), round(x0, 4), round(top + y1 * (1 - top), 4), round(x1, 4)]


def hidden_areas(original: bytes, masked: bytes) -> list[list[float]]:
    """Where the gateway hid something, as [ymin, xmin, ymax, xmax] fractions of the ORIGINAL photo, for the review
    screen (one photo, hidden areas drawn as striped boxes). Worked out by comparing the two copies, so it covers
    every masking method: a copy cut below the Rx line (shorter, same width) hides the top strip; blacked-out fields
    are pixels black in the masked copy that were not dark in the original."""
    import cv2
    import numpy as np

    o = photo.decode(original)
    try:
        m = photo.decode(masked)
    except ValueError:
        return []
    if o.shape[1] != m.shape[1] or m.shape[0] > o.shape[0]:
        return []
    img_h, img_w = o.shape[:2]
    top = img_h - m.shape[0]  # rows cut off above the Rx line
    out = [[0.0, 0.0, round(top / img_h, 4), 1.0]] if top > 0 else []
    s = min(1.0, 800 / img_w)  # a small copy: fast, and JPEG noise averages out
    os_ = cv2.resize(o[top:], None, fx=s, fy=s, interpolation=cv2.INTER_AREA).max(axis=2).astype(int)
    ms = cv2.resize(m, None, fx=s, fy=s, interpolation=cv2.INTER_AREA).max(axis=2).astype(int)
    black = ((ms < 30) & (os_ - ms > 40)).astype(np.uint8)
    black = cv2.morphologyEx(black, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(black)
    h, w = black.shape
    for x, y, bw, bh, area in stats[1:n]:
        if area < 0.0008 * h * w or area < 0.4 * bw * bh:  # specks, or not box-shaped
            continue
        y0, y1 = (y / s + top) / img_h, ((y + bh) / s + top) / img_h
        out.append([round(y0, 4), round(x / w, 4), round(min(1.0, y1), 4), round((x + bw) / w, 4)])
    return out
