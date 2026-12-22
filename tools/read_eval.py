"""Run the app's reader (read.read + read.second_look + read.confidence) on a folder of photos, one JSON per photo,
in the same format as tools/rx_extract.py, so docs/analysis/prescription-test/scripts/score_kaggle.py can score it.

Only for photos allowed to go to Gemini (masked copies, or the public Kaggle originals: user, 2026-12-21).
docker run --rm --env-file .env -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app -v "$PWD/config":/app/config \
  -v "$PWD/tools":/app/tools --entrypoint python sehat-saathi-rag-poc-app /app/tools/read_eval.py /in /out [no_second_look]
"""
import json
import os
import sys
import time

sys.path.insert(0, "/app")
from app.rx import read  # noqa: E402


def main(src, out, mode=""):
    os.makedirs(out, exist_ok=True)
    for f in sorted(os.listdir(src)):
        if not f.lower().endswith((".jpg", ".jpeg")):
            continue
        target = f"{out}/{os.path.splitext(f)[0].replace('.masked', '')}.json"
        if os.path.exists(target):
            continue
        jpeg = open(f"{src}/{f}", "rb").read()
        t = time.time()
        try:
            data = read.read(jpeg)
            if mode != "no_second_look":
                data = read.second_look(jpeg, data)
            for m in data.get("medicines") or []:
                m["confidence"] = read.confidence(m)
            data["_meta"]["total_seconds"] = round(time.time() - t, 1)
        except Exception as e:  # noqa: BLE001 - recorded, run continues
            data = {"_meta": {"error": f"{type(e).__name__}: {e}"[:300]}}
        json.dump(data, open(target, "w"), indent=1, ensure_ascii=False)
        print(f, data["_meta"].get("total_seconds"), data["_meta"].get("error", ""), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
