"""Add line positions (boxes) to prescriptions read before the reader returned them (before 2026-12-22).

For each prescription with medicine lines or visit notes that have no box: one quick Gemini call (3.6 Flash, no
thinking) on the MASKED copy only, given the numbered lines already read, returns where each is written
(box_2d, 0-1000). Boxes are mapped to the original photo (a copy cropped below Rx starts lower: the crop share is
the difference in height between the original and the masked copy, same width) and stored like new readings
(rx_lines.as_read.box, rx_followups.box). Nothing else changes; the lines are not read again.

docker compose exec app python /app/tools/backfill_boxes.py [status ...]      (default: awaiting_verification)
"""
import base64
import json
import sys

import cv2
import numpy as np
from psycopg.types.json import Jsonb

sys.path.insert(0, "/app")
from app import config, db  # noqa: E402
from app.rx import read, service  # noqa: E402

PROMPT = """This is a photo of a doctor's prescription (parts may be blacked out on purpose). Below are lines already read
from it, numbered. For each number, give where that line is written on the photo: box_2d = [ymin, xmin, ymax, xmax]
normalised 0-1000 (y from the top, x from the left), covering the whole written line with its dose and duration.
If a line cannot be found, give null for it.

Lines:
{lines}

Return JSON only: {"lines": [{"n": 1, "box_2d": [ymin, xmin, ymax, xmax] or null}, ...]}"""


def crop_top(rx_id: int) -> float:
    d = service.folder(rx_id)
    o = cv2.imdecode(np.frombuffer((d / "original.jpg").read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    m = cv2.imdecode(np.frombuffer((d / "masked.jpg").read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    if o is None or m is None or o.shape[1] != m.shape[1] or m.shape[0] >= o.shape[0]:
        return 0.0
    return round(1 - m.shape[0] / o.shape[0], 4)


def backfill(rx_id: int, conn) -> int:
    lines = conn.execute("SELECT id, written, as_read FROM rx_lines WHERE prescription_id = %s AND source = 'ai' ORDER BY n",
                         (rx_id,)).fetchall()
    fus = conn.execute("SELECT id, text, box FROM rx_followups WHERE prescription_id = %s ORDER BY id", (rx_id,)).fetchall()
    todo = [("line", lid, w) for lid, w, ar in lines if not (ar or {}).get("box")]
    seen = {}
    for fid, t, box in fus:                                   # a visit and a test from the same note share one box
        if not box:
            seen.setdefault(t, []).append(fid)
    todo += [("fu", ids, t) for t, ids in seen.items()]
    masked = service.folder(rx_id) / "masked.jpg"
    if not todo or not masked.exists():
        return 0
    numbered = "\n".join(f"{k}. {t}" for k, (_kind, _id, t) in enumerate(todo, 1))
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(masked.read_bytes()).decode()}},
             {"text": PROMPT.replace("{lines}", numbered)}]
    out = read._gemini(config.RX_READ_MODEL, parts, 120, config.RX_CHECK_THINKING).get("lines", [])
    rep = {"crop_top": crop_top(rx_id)}
    done = 0
    for k, (kind, ident, _t) in enumerate(todo, 1):
        box = service.photo_box(next((x.get("box_2d") for x in out if x.get("n") == k), None), rep)
        if not box:
            continue
        if kind == "line":
            conn.execute("UPDATE rx_lines SET as_read = coalesce(as_read, '{}'::jsonb) || %s WHERE id = %s",
                         (Jsonb({"box": box}), ident))
        else:
            conn.execute("UPDATE rx_followups SET box = %s WHERE id = ANY(%s)", (Jsonb(box), ident))
        done += 1
    return done


def main(statuses):
    db.init()
    with db.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM prescriptions WHERE status = ANY(%s) ORDER BY id", (statuses,))]
    for rx_id in ids:
        with db.connect() as conn:
            try:
                n = backfill(rx_id, conn)
                print(f"#{rx_id}: {n} boxes added", flush=True)
            except Exception as exc:  # noqa: BLE001 - one prescription failing does not stop the rest
                print(f"#{rx_id}: failed ({type(exc).__name__})", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or ["awaiting_verification"])
