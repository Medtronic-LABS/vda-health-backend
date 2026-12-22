"""Run only the privacy gateway on a folder of photos (no AI, run with --network none).

Writes <out>/<name>.masked.jpg for every photo it would send, and <out>/summary.json with each report
(decisions, methods and reasons: never OCR text).

docker run --rm --network none -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app -v "$PWD/config":/app/config \
  -v "$PWD/tools":/app/tools --entrypoint python sehat-saathi-rag-poc-app /app/tools/mask_eval.py /in /out
"""
import json
import os
import sys

sys.path.insert(0, "/app")
from app.privacy import photo  # noqa: E402


def main(src, out):
    os.makedirs(out, exist_ok=True)
    summ = {}
    for f in sorted(os.listdir(src)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        name = os.path.splitext(f)[0]
        res = photo.mask(open(f"{src}/{f}", "rb").read())
        if res["decision"] == "send":
            open(f"{out}/{name}.masked.jpg", "wb").write(res["image"])
        summ[name] = res["report"]
        print(name, res["decision"], res["report"]["method"], flush=True)
    json.dump(summ, open(f"{out}/summary.json", "w"), indent=1)
    sent = sum(r["decision"] == "send" for r in summ.values())
    print(f"sent {sent} of {len(summ)}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
