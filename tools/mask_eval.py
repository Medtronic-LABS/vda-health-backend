"""Run the privacy gateway (app/privacy/photo.py) over the sample OPD cards and report what it did.

The original photos are only read by the program (mounted read-only); nobody opens them. Masked copies go to
<out>/<set>/cardNN.jpg; the report has decisions, methods, check counts and timings, never OCR text.
Card numbers follow the same order as tools/mask_opd_card.py (sorted walk of the .jpeg files).

docker run --rm --network none -v <samples-1>:/rx1:ro -v <samples-2>:/rx2:ro -v <out>:/out \
  -v "$PWD/app":/app/app sehat-saathi-rag-poc-app python /app/app/../tools_mask_eval.py   (see README)
"""
import json
import os
import sys
import time

sys.path.insert(0, "/app")
from app.privacy import photo  # noqa: E402


def cards(root):
    out = []
    for d, _, files in sorted(os.walk(root)):
        if "masked" in d.split(os.sep):
            continue
        for f in sorted(files):
            if f.lower().endswith(".jpeg"):
                out.append(os.path.join(d, f))
    return out


def main(out_dir, *sets):
    summary = {"cards": {}, "totals": {}}
    for spec in sets:
        name, root = spec.split("=", 1)
        os.makedirs(f"{out_dir}/{name}", exist_ok=True)
        for i, p in enumerate(cards(root), 1):
            cid = f"{name}/card{i:02d}"
            data = open(p, "rb").read()
            img = photo.decode(data)
            q = photo.quality(img)
            res = photo.mask(data)
            if res["image"]:
                open(f"{out_dir}/{cid}.jpg", "wb").write(res["image"])
            summary["cards"][cid] = {"quality": q, **res["report"]}
            r = res["report"]
            print(cid, r["decision"], r["method"], r["reasons"], r.get("checks"), r["seconds"], "s",
                  "quality:", "ok" if q["ok"] else q["problems"], flush=True)
    c = summary["cards"].values()
    secs = sorted(x["seconds"] for x in c)
    summary["totals"] = {
        "cards": len(c), "send": sum(x["decision"] == "send" for x in c),
        "by_method": {m: sum(x["method"] == m for x in c) for m in sorted({x["method"] for x in c})},
        "reasons": {k: sum(k in x["reasons"] for x in c) for k in sorted({k for x in c for k in x["reasons"]})},
        "quality_problems": sum(not x["quality"]["ok"] for x in c),
        "median_seconds": secs[len(secs) // 2], "max_seconds": secs[-1]}
    json.dump(summary, open(f"{out_dir}/mask-eval.json", "w"), indent=1)
    print(json.dumps(summary["totals"], indent=1))


if __name__ == "__main__":
    main(sys.argv[1], *sys.argv[2:])
