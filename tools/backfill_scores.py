"""Give a confidence score to medicine lines read before scores existed (one-reading reader, before 2026-12-21).

For each prescription with AI lines that have no score: ONE check reading (3.6 Flash, no thinking) of the MASKED copy,
then the stored names are compared with it and with the official medicine lists, exactly like new readings
(read.annotate + read.confidence: 95 / 91 / 60). The stored lines are not changed, only rx_lines.score and
as_read.check / as_read.catalogue are added.

docker compose run --rm --no-deps -v "$PWD/tools":/app/tools --entrypoint python app /app/tools/backfill_scores.py [status ...]
(default: awaiting_verification)
"""
import base64
import sys

from psycopg.types.json import Jsonb

sys.path.insert(0, "/app")
from app import config, db  # noqa: E402
from app.rx import read, service  # noqa: E402


def backfill(rx_id: int, conn) -> int:
    rows = conn.execute("SELECT id, coalesce(ai_name, name), strength FROM rx_lines "
                        "WHERE prescription_id = %s AND source = 'ai' AND score IS NULL ORDER BY n", (rx_id,)).fetchall()
    masked = service.folder(rx_id) / "masked.jpg"
    if not rows or not masked.exists():
        return 0
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(masked.read_bytes()).decode()}},
             {"text": read.READ_PROMPT}]
    check = read._read_once(parts, config.RX_READ_MODEL, config.RX_CHECK_THINKING, 120)
    data = {"medicines": [{"name": name, "strength": strength} for _id, name, strength in rows]}
    read.annotate(data, check)
    for (lid, _n, _s), m in zip(rows, data["medicines"]):
        score = read.confidence(m)
        conn.execute("UPDATE rx_lines SET score = %s, as_read = coalesce(as_read, '{}'::jsonb) || %s WHERE id = %s",
                     (score, Jsonb({"check": m.get("check"), "catalogue": m.get("catalogue")}), lid))
    return len(rows)


def main(statuses):
    db.init()
    with db.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM prescriptions WHERE status = ANY(%s) ORDER BY id", (statuses,))]
    for rx_id in ids:
        with db.connect() as conn:
            try:
                print(f"#{rx_id}: {backfill(rx_id, conn)} lines scored", flush=True)
            except Exception as exc:  # noqa: BLE001 - one prescription failing does not stop the rest
                print(f"#{rx_id}: failed ({type(exc).__name__})", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or ["awaiting_verification"])
