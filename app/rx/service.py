"""Prescription flow: photo -> privacy gateway -> AI reading -> rules -> waits for the ANM/MO.

A small background worker (one prescription at a time) runs the slow steps after the upload:
  uploaded -> masking -> reading -> awaiting_verification
                     \-> not_sent (the gateway is not sure: nothing goes to the AI; the ANM/MO types the lines)
Only the masked copy ever reaches the AI. The original stays in data/rx/<id>/original.jpg for the patient and
the ANM/MO.
"""
import re
import threading

from psycopg.types.json import Jsonb

from .. import config, db
from ..privacy import photo
from ..util import log
from . import read, rules

_stop = threading.Event()
_wake = threading.Event()


def folder(rx_id: int):
    d = config.RX_DIR / str(rx_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ upload
def upload(patient_id: str, data: bytes) -> dict:
    """Quality check first: a bad photo is not stored, the app asks for a retake."""
    img = photo.decode(data)
    q = photo.quality(img)
    if not q["ok"]:
        return {"status": "retake", "problems": q["problems"]}
    with db.connect() as conn:
        rx_id = conn.execute("INSERT INTO prescriptions (patient_id, status, quality) VALUES (%s, 'uploaded', %s) RETURNING id",
                             (patient_id, Jsonb(q["measures"]))).fetchone()[0]
        db.event(conn, "patient", "prescription", rx_id, "uploaded")
    (folder(rx_id) / "original.jpg").write_bytes(data)
    _wake.set()
    return {"status": "uploaded", "id": rx_id}


# ------------------------------------------------------------------ processing
def start() -> threading.Thread:
    with db.connect() as conn:   # interrupted by a restart: start again
        conn.execute("UPDATE prescriptions SET status = 'uploaded' WHERE status IN ('masking', 'reading')")
    t = threading.Thread(target=_loop, name="rx-worker", daemon=True)
    t.start()
    return t


def stop() -> None:
    _stop.set()
    _wake.set()


def _loop() -> None:
    while not _stop.is_set():
        with db.connect() as conn:
            row = conn.execute("""UPDATE prescriptions SET status = 'masking'
                                   WHERE id = (SELECT id FROM prescriptions WHERE status = 'uploaded' ORDER BY id
                                               FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id""").fetchone()
        if not row:
            _wake.wait(3)
            _wake.clear()
            continue
        try:
            process(row[0])
        except Exception as exc:  # the worker must keep going
            log.exception("prescription %s failed", row[0])
            with db.connect() as conn:
                conn.execute("UPDATE prescriptions SET status = 'failed', error = %s WHERE id = %s", (str(exc)[:300], row[0]))
                db.event(conn, "system", "prescription", row[0], "failed", {"error": str(exc)[:200]})


def process(rx_id: int) -> None:
    d = folder(rx_id)
    res = photo.mask((d / "original.jpg").read_bytes())
    with db.connect() as conn:
        conn.execute("UPDATE prescriptions SET mask = %s WHERE id = %s", (Jsonb(res["report"]), rx_id))
        db.event(conn, "system", "prescription", rx_id, "masked",
                 {"decision": res["decision"], "method": res["report"]["method"], "reasons": res["report"]["reasons"]})
        if res["decision"] != "send":
            conn.execute("UPDATE prescriptions SET status = 'not_sent' WHERE id = %s", (rx_id,))
            return
        conn.execute("UPDATE prescriptions SET status = 'reading' WHERE id = %s", (rx_id,))
    (d / "masked.jpg").write_bytes(res["image"])
    reading = read.read(res["image"])                     # only the masked copy is sent
    meds = reading.get("medicines") or []
    written = [m.get("written") or "" for m in meds]
    try:
        ai_lines = read.interpret(written)
    except Exception as exc:
        log.warning("prescription %s: AI cross-check failed (%s); lines are flagged", rx_id, exc)
        ai_lines = None
    try:
        names = {x.get("n"): x.get("suggested_name") for x in read.suggest(written)}
    except Exception:
        names = {}
    with db.connect() as conn:
        for i, m in enumerate(meds, 1):
            line = build_line(m.get("written") or "", m.get("form") or "tablet", m.get("status"),
                              ai=None if ai_lines is None else next((x for x in ai_lines if x.get("n") == i), {}),
                              fields=m)
            as_read = {f: m.get(f) for f in ("strength", "pattern", "frequency", "timing", "duration", "food", "as_needed")}
            as_read["check"] = m.get("check")
            as_read["box"] = photo_box(m.get("box_2d"), res["report"])
            as_read["in_medicine_list"] = (m.get("catalogue") or {}).get("found")
            _insert_line(conn, rx_id, i, "ai", m.get("name"), names.get(i), m.get("strength"), m.get("status"), line,
                         score=m.get("score"), as_read=as_read)
        for o in reading.get("other") or []:
            add_followup_from_text(conn, rx_id, o.get("type"), o.get("text") or "",
                                   box=photo_box(o.get("box_2d"), res["report"]))
        keep = {k: reading.get(k) for k in ("date_on_card", "diagnosis", "other", "_meta")}
        conn.execute("UPDATE prescriptions SET status = 'awaiting_verification', reading = %s WHERE id = %s",
                     (Jsonb(keep), rx_id))
        db.event(conn, "system", "prescription", rx_id, "read", {"lines": len(meds), "model": reading["_meta"]["model"],
                                                                  "seconds": reading["_meta"]["seconds"]})


def build_line(written: str, form: str, line_status: str | None, ai: dict | None = None, fields: dict | None = None) -> dict:
    """Fixed rules (+ the AI's cross-check when given) -> schedule, flags and confidence. fields = the reader's own
    fields for the line (pattern, frequency, amount, duration ...), used when the written text does not say."""
    if line_status == "already_on" and "continue" not in written.lower():
        rl = {"kind": "history", "slots": {}, "dose_unit": None, "days": None, "food": None, "flags": [], "notes": []}
    elif line_status == "crossed_out":
        rl = {"kind": "crossed_out", "slots": {}, "dose_unit": None, "days": None, "food": None, "flags": [], "notes": []}
    else:
        rl = rules.rules(written, form, fields)
    flags = list(rl.get("flags", []))
    diffs = []
    if ai is None:
        flags.append("AI cross-check not available")
    elif ai:
        diffs = rules.compare(ai, rl)
        flags += diffs + [f"AI: {u}" for u in (ai.get("unclear") or [])]
    return {"kind": rl["kind"], "slots": rl.get("slots") or {}, "dose_unit": rl.get("dose_unit"), "days": rl.get("days"),
            "food": rl.get("food"), "notes": rl.get("notes", []), "flags": flags, "ai": ai or None, "form": form,
            "confidence": "flagged" if flags else "confident", "written": written}


def _insert_line(conn, rx_id, n, source, name, suggested, strength, line_status, ln, score=None, as_read=None) -> int:
    return conn.execute(
        """INSERT INTO rx_lines (prescription_id, n, source, written, name, suggested_name, form, strength, line_status,
                                 kind, slots, dose_unit, days, food, notes, flags, ai, confidence, score, as_read)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (rx_id, n, source, ln["written"], name, suggested if suggested and suggested != name else None, ln["form"], strength,
         line_status, ln["kind"], Jsonb(ln["slots"]), ln["dose_unit"], ln["days"], ln["food"], Jsonb(ln["notes"]),
         Jsonb(ln["flags"]), Jsonb(ln["ai"]) if ln["ai"] else None, ln["confidence"], score,
         Jsonb(as_read) if as_read is not None else None)).fetchone()[0]


def add_line(conn, rx_id: int, written: str, form: str, by: str) -> int:
    """A line typed by the ANM/MO (missed by the AI, or a photo that was not sent)."""
    n = conn.execute("SELECT coalesce(max(n), 0) + 1 FROM rx_lines WHERE prescription_id = %s", (rx_id,)).fetchone()[0]
    ln = build_line(written, form, "new", ai={})
    line_id = _insert_line(conn, rx_id, n, "anm", None, None, None, "new", ln)
    db.event(conn, by, "prescription", rx_id, "line_added", {"line": n})
    return line_id


TEST_HINT = re.compile(r"report|hba1c|fbg|ppbg|rbs|sugar|kft|rft|lft|cbc|lipid|profile|panel|renal|electrolyte|thyroid|tsh|"
                       r"urine|ecg|x-?ray|test|investigation", re.I)


def hidden_areas(rx_id: int) -> list:
    """Where the privacy gateway hid something, as [ymin, xmin, ymax, xmax] fractions of the ORIGINAL photo, for the review
    screen (one photo, hidden areas drawn as striped boxes; 2026-12-23). Worked out by comparing the two copies, so it
    covers every masking method and older prescriptions: a copy cut below the Rx line (shorter, same width) hides the top
    strip; blacked-out fields are pixels that are black in the masked copy but were not dark in the original. Cached in
    hidden.json next to the photos (recomputed if the masked copy is newer)."""
    import json
    import cv2
    import numpy as np
    d = folder(rx_id)
    o_f, m_f, cache = d / "original.jpg", d / "masked.jpg", d / "hidden.json"
    if not (o_f.exists() and m_f.exists()):
        return []
    if cache.exists() and cache.stat().st_mtime >= m_f.stat().st_mtime:
        return json.loads(cache.read_text())
    o = cv2.imdecode(np.frombuffer(o_f.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    m = cv2.imdecode(np.frombuffer(m_f.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if o is None or m is None or o.shape[1] != m.shape[1] or m.shape[0] > o.shape[0]:
        return []
    H, W = o.shape[:2]
    top = H - m.shape[0]                                    # rows cut off above the Rx line
    out = [[0.0, 0.0, round(top / H, 4), 1.0]] if top > 0 else []
    s = min(1.0, 800 / W)                                   # work on a small copy: fast, and JPEG noise averages out
    os_ = cv2.resize(o[top:], None, fx=s, fy=s, interpolation=cv2.INTER_AREA).max(axis=2).astype(int)
    ms = cv2.resize(m, None, fx=s, fy=s, interpolation=cv2.INTER_AREA).max(axis=2).astype(int)
    black = ((ms < 30) & (os_ - ms > 40)).astype(np.uint8)
    black = cv2.morphologyEx(black, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(black)
    h, w = black.shape
    for x, y, bw, bh, area in stats[1:n]:
        if area < 0.0008 * h * w or area < 0.4 * bw * bh:   # specks, or not box-shaped
            continue
        y0, y1 = (y / s + top) / H, ((y + bh) / s + top) / H
        out.append([round(y0, 4), round(x / w, 4), round(min(1.0, y1), 4), round((x + bw) / w, 4)])
    cache.write_text(json.dumps(out))
    return out


def photo_box(box, mask_report: dict) -> list | None:
    """The reader's box_2d [ymin, xmin, ymax, xmax] (0-1000, on the masked copy) -> the same box on the original photo,
    as fractions 0-1. A copy cropped below Rx starts lower on the photo (mask report "crop_top")."""
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
        return None
    y0, x0, y1, x1 = (max(0.0, min(1000.0, float(v))) / 1000 for v in box)
    if y1 <= y0 or x1 <= x0:
        return None
    top = float((mask_report or {}).get("crop_top") or 0)
    return [round(top + y0 * (1 - top), 4), round(x0, 4), round(top + y1 * (1 - top), 4), round(x1, 4)]


def add_followup_from_text(conn, rx_id: int, kind: str | None, text: str, box: list | None = None) -> None:
    """A follow-up becomes a visit reminder (backlog 15a); a review "with reports" also gets a test reminder,
    about 5 days before the visit. Tests without a follow-up get no reminder of their own."""
    if kind != "follow_up" or not text.strip():
        return
    days = rules.follow_up(text)
    conn.execute("INSERT INTO rx_followups (prescription_id, kind, text, days, box) VALUES (%s, 'visit', %s, %s, %s)",
                 (rx_id, text, days, Jsonb(box) if box else None))
    if TEST_HINT.search(text):
        conn.execute("INSERT INTO rx_followups (prescription_id, kind, text, days, box) VALUES (%s, 'test', %s, %s, %s)",
                     (rx_id, text, max(days - 5, 1) if days else None, Jsonb(box) if box else None))
