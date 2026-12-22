"""Experiment (2026-12-22): "zoom-in" re-reading of medicine NAMES from close-up crops of each line. Not used by the app.

For each photo, using a stored main reading (e.g. runs-129/app-v2-rule/cardNNN.json):
  1. locate: one Gemini 3.6 Flash call returns a box (bbox_2d, 0-1000) for each medicine line of the main reading
  2. crop each line (small padding), upscale so the long side is about 1600 px (at most 3x)
  3. zoom read: one Flash call with all crops (numbered), "give the medicine name exactly as written, or 'unclear'"
Output per photo: <out>/<card>.json {"names": [{"n", "main", "zoom", "box"}], "_meta": {tokens, seconds}}.
Only for photos allowed to Gemini (public Kaggle originals: user, 2026-12-21).

docker run --rm --env-file .env -v <photos>:/in:ro -v <main_run>:/main:ro -v <out>:/out -v "$PWD/app":/app/app:ro \
  -v "$PWD/config":/app/config:ro -v "$PWD/tools":/app/tools:ro --entrypoint python sehat-saathi-rag-poc-app \
  /app/tools/zoom_eval.py /in /main /out [thinking]
"""
import base64
import json
import os
import sys
import time

import cv2

sys.path.insert(0, "/app")
from app import config  # noqa: E402
from app.rx.read import _gemini  # noqa: E402

LOCATE = """This is a photo of a doctor's prescription. Below is the list of medicines on it, in order. For each one, give
the box around its whole line (the medicine name and what is written next to it on the same line), as bbox_2d
[x1, y1, x2, y2] with coordinates normalised to 0-1000 (x from the left edge, y from the top edge).

Medicines:
{lines}

Return JSON only: {"lines": [{"n": 1, "bbox_2d": [x1, y1, x2, y2]}, ...]}"""

ZOOM = """Each numbered image is a close-up of ONE line of an Indian handwritten prescription. For each image, give the
medicine name exactly as written on that line (without Tab/Cap/Syp/Inj and without the strength). Read the letters
carefully; do not correct the spelling. If you cannot read it, give "unclear".

Return JSON only: {"lines": [{"n": 1, "name": "..."}, ...]}"""


def b64(img):
    return base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes()).decode()


def usage_tokens(u):
    return {"in": u.get("promptTokenCount", 0), "out": u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)}


def main(src, main_dir, out, thinking="high"):
    os.makedirs(out, exist_ok=True)
    for f in sorted(os.listdir(src)):
        card = os.path.splitext(f)[0]
        target = f"{out}/{card}.json"
        if os.path.exists(target) or not os.path.exists(f"{main_dir}/{card}.json"):
            continue
        meds = [m for m in json.load(open(f"{main_dir}/{card}.json")).get("medicines") or [] if m.get("name")]
        img = cv2.imread(f"{src}/{f}")
        rec = {"names": [], "_meta": {}}
        if img is None or not meds:
            json.dump(rec, open(target, "w"))
            continue
        H, W = img.shape[:2]
        t = time.time()
        try:
            lines = "\n".join(f"{i}. {m.get('written') or m['name']}" for i, m in enumerate(meds, 1))
            loc = _gemini(config.RX_READ_MODEL, [{"inline_data": {"mime_type": "image/jpeg", "data": b64(img)}},
                                                  {"text": LOCATE.replace("{lines}", lines)}], 120, "minimal")
            boxes = {x.get("n"): x.get("bbox_2d") for x in loc.get("lines") or [] if isinstance(x, dict)}
            parts, order = [], []
            for i, m in enumerate(meds, 1):
                b = boxes.get(i)
                if not (isinstance(b, list) and len(b) == 4):
                    continue
                x1, y1, x2, y2 = (max(0.0, min(1000.0, float(v))) / 1000 for v in b)
                if x2 <= x1 or y2 <= y1:
                    continue
                py, px = 0.012, 0.02
                crop = img[int(max(0, (y1 - py) * H)):int(min(H, (y2 + py) * H)), int(max(0, (x1 - px) * W)):int(min(W, (x2 + px) * W))]
                if crop.size == 0:
                    continue
                s = min(3.0, 1600 / max(crop.shape[:2]))
                if s > 1:
                    crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
                parts += [{"text": f"Image {len(order) + 1}:"}, {"inline_data": {"mime_type": "image/jpeg", "data": b64(crop)}}]
                order.append((i, b))
            zoom = {}
            zu = {}
            if order:
                z = _gemini(config.RX_READ_MODEL, parts + [{"text": ZOOM}], 180, thinking)
                zu = z.get("_usage", {})
                zoom = {x.get("n"): x.get("name") for x in z.get("lines") or [] if isinstance(x, dict)}
            for k, (i, b) in enumerate(order, 1):
                rec["names"].append({"n": i, "main": meds[i - 1]["name"], "zoom": zoom.get(k), "box": b})
            rec["_meta"] = {"seconds": round(time.time() - t, 1), "locate": usage_tokens(loc.get("_usage", {})),
                            "zoom": usage_tokens(zu), "thinking": thinking, "boxed": len(order), "medicines": len(meds)}
        except Exception as e:  # noqa: BLE001 - recorded
            rec["_meta"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        json.dump(rec, open(target, "w"), indent=1, ensure_ascii=False)
        print(card, rec["_meta"].get("seconds"), rec["_meta"].get("boxed"), rec["_meta"].get("error", ""), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:5])
