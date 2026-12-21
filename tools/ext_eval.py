"""Run outside sample prescriptions (e.g. the Kaggle set) through the same chain as the app:
privacy gateway -> Gemini reading of the masked copy -> fixed rules + AI cross-check + name suggestions.
Nothing is stored in the database. Output per photo: <out>/<name>.masked.jpg (only if the gateway sent it) and
<out>/<name>.json (gateway report, reading, lines with schedule and flags). The original never goes to the AI.

docker run --rm --env-file .env -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app -v "$PWD/tools":/app/tools \
  --entrypoint python sehat-saathi-rag-poc-app /app/tools/ext_eval.py /in /out
"""
import json
import os
import sys

sys.path.insert(0, "/app")
from app.privacy import photo  # noqa: E402
from app.rx import read, rules  # noqa: E402
from app.rx.service import build_line  # noqa: E402


def main(src, out, mode="gateway"):
    """mode "hand": the photos were already cropped by hand to the medicine area (no identity); skip the gateway."""
    for f in sorted(os.listdir(src)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        name = os.path.splitext(f)[0]
        target = f"{out}/{name}.json"
        if os.path.exists(target):
            continue
        data = open(f"{src}/{f}", "rb").read()
        if mode == "hand":
            res = {"decision": "send", "image": data, "report": {"method": "hand_crop", "decision": "send", "reasons": []}}
        else:
            res = photo.mask(data)
        rec = {"photo": f, "quality": photo.quality(photo.decode(data)), "mask": res["report"]}
        if res["decision"] == "send":
            open(f"{out}/{name}.masked.jpg", "wb").write(res["image"])
            reading = read.read(res["image"])
            meds = reading.get("medicines") or []
            written = [m.get("written") or "" for m in meds]
            try:
                ai = read.interpret(written)
            except Exception as exc:
                ai, rec["cross_check_error"] = None, str(exc)[:200]
            try:
                names = {x.get("n"): x.get("suggested_name") for x in read.suggest(written)}
            except Exception:
                names = {}
            lines = []
            for i, m in enumerate(meds, 1):
                ln = build_line(m.get("written") or "", m.get("form") or "tablet", m.get("status"),
                                ai=None if ai is None else next((x for x in ai if x.get("n") == i), {}))
                lines.append({"n": i, "reading": m, "suggested_name": names.get(i), **ln})
            fus = [{"text": o.get("text"), "days": rules.follow_up(o.get("text") or "")}
                   for o in reading.get("other") or [] if o.get("type") == "follow_up"]
            rec.update(reading={k: reading.get(k) for k in ("date_on_card", "diagnosis", "other", "_meta")},
                       lines=lines, follow_ups=fus)
        json.dump(rec, open(target, "w"), indent=1, ensure_ascii=False)
        print(name, res["decision"], res["report"]["method"], res["report"]["reasons"], len(rec.get("lines", [])), "lines", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
