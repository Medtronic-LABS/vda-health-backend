"""Does preparing the photo before OCR help the privacy gateway? (2026-12-18)

The gateway runs as in the app, except that every OCR call sees an improved copy (variant from
tools/preprocess_variants.py); what would be sent is still cut from the original colour photo (reading is best on
the original, learnings section 5.4). "deskew" straightens the photo first, so the sent copy is straightened too.

docker run --rm --network none -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app -v "$PWD/tools":/app/tools \
  sehat-saathi-rag-poc-app python /app/tools/mask_preprocess_eval.py /in /out <variant|none> [aiims]
Output: <out>/<variant>/report.json (decision, method, reasons per photo; no OCR text) and <out>/<variant>/sent/*.jpg
"aiims": the inputs are the AIIMS folders (/rx1, /rx2), card names as in tools/mask_eval.py.
"""
import json
import os
import sys

import cv2

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/tools")
from app.privacy import body, photo  # noqa: E402
from preprocess_variants import VARIANTS, deskew, flatten, uvdoc  # noqa: E402

_ocr = photo._ocr


def main(src, out, variant, aiims=""):
    os.makedirs(f"{out}/{variant}/sent", exist_ok=True)
    fn = VARIANTS.get(variant)
    if variant not in ("none", "deskew", "flatten", "uvdoc") and variant != "shading_deskew":
        def ocr(img, kind="en"):
            v = fn(img)
            boxes = _ocr(cv2.cvtColor(v, cv2.COLOR_GRAY2BGR) if v.ndim == 2 else v, kind)
            sx, sy = img.shape[1] / v.shape[1], img.shape[0] / v.shape[0]     # small1024: back to photo pixels
            if (sx, sy) != (1.0, 1.0):
                boxes = [(b * [sx, sy], t) for b, t in boxes]
            return boxes
        photo._ocr = body._ocr = ocr
    if variant == "shading_deskew":
        def ocr(img, kind="en"):
            return _ocr(VARIANTS["shading"](img), kind)
        photo._ocr = body._ocr = ocr
    if aiims:
        from mask_eval import cards
        items = [(f"{n}-card{i:02d}", p) for n, r in (("set1", "/rx1"), ("set2", "/rx2")) for i, p in enumerate(cards(r), 1)]
    else:
        items = [(os.path.splitext(f)[0], f"{src}/{f}") for f in sorted(os.listdir(src), key=lambda x: (len(x), x))
                 if f.lower().endswith((".jpg", ".jpeg", ".png"))]
    rep = {}
    for k, p in items:
        data = open(p, "rb").read()
        if variant in ("deskew", "shading_deskew", "flatten", "uvdoc"):   # these change the photo itself
            f = {"flatten": flatten, "uvdoc": uvdoc}.get(variant, deskew)
            data = cv2.imencode(".jpg", f(photo.decode(data)), [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()
        res = photo.mask(data)
        r = res["report"]
        rep[k] = {"decision": res["decision"], "method": r.get("method"), "reasons": r.get("reasons"),
                  "layout": r.get("layout"), "seconds": r.get("seconds")}
        if res["image"]:
            open(f"{out}/{variant}/sent/{k}.jpg", "wb").write(res["image"])
        print(variant, k, res["decision"], r.get("method"), r.get("reasons"), flush=True)
    json.dump(rep, open(f"{out}/{variant}/report.json", "w"), indent=1)
    print(variant, "sent", sum(v["decision"] == "send" for v in rep.values()), "of", len(rep))


if __name__ == "__main__":
    main(*sys.argv[1:5])
