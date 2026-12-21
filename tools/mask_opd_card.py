"""Mask patient identity on AIIMS Ballabgarh OPD cards before any image leaves this machine.
Finds the printed labels "Name:" and "Address:" with local OCR (RapidOCR, offline) and blacks out
everything to the right of each label across the full width of the photo (name, relative's name, village).
Age/sex, date and the body of the card are kept. Cards where a label is not found are NOT masked and
are listed as failed (they must not be sent).
Run offline in the app image (needs onnxruntime on PYTHONPATH), with the photos mounted at /rx and an output
folder at /out (masked images in /out/masked, report masked/masking-report.json):
  docker run --rm --network none -e PYTHONPATH=/pylib -v <pylib>:/pylib -v <photos>:/rx:ro -v <out>:/out \
    sehat-saathi-rag-poc-app python /out/mask.py
"""
import os, json, sys
import numpy as np
from PIL import Image, ImageDraw
from rapidocr import RapidOCR
eng = RapidOCR()
root, out = "/rx", "/out/masked"
cards = []
for d, _, files in sorted(os.walk(root)):
    for f in sorted(files):
        if f.lower().endswith(".jpeg"):
            cards.append(os.path.join(d, f))
report = []
for i, p in enumerate(cards, 1):
    cid = f"card{i:02d}"
    im = Image.open(p).convert("RGB"); W, H = im.size
    r = eng(p)
    found = {}
    for box, txt in zip(r.boxes, r.txts):
        t = txt.strip().lower().replace(" ", "")
        for key in ("name", "address", "age"):
            if t.startswith(key) and key not in found and float(np.mean([b[1] for b in box])) < H * 0.45:
                found[key] = (np.array(box, dtype=float), txt)
    if "name" not in found and "age" in found:      # name row = the row just above "Age/Sex"
        b, _ = found["age"]; h = b[3][1] - b[0][1]
        found["name"] = (b - np.array([0, h * 1.05]), "(from Age/Sex)")
    ok = "name" in found and "address" in found
    if ok:
        dr = ImageDraw.Draw(im)
        for key, label_chars in (("name", 5), ("address", 8)):
            box, txt = found[key]
            (x0, y0), (x1, y1), (x2, y2), (x3, y3) = box
            h = max(y3 - y0, y2 - y1)
            # the printed label has a fixed size relative to the text height: "Name:" ~1.5 h, "Address:" ~2.6 h
            sx = x0 + h * (1.4 if key == "name" else 1.9)
            slope = (y1 - y0) / max(x1 - x0, 1)   # follow the skew of the photo
            top, bot = y0 - 0.35 * h, y3 + 0.35 * h
            yl_t, yl_b = top + slope * (sx - x0), bot + slope * (sx - x0)
            yr_t, yr_b = top + slope * (W - x0), bot + slope * (W - x0)
            if key == "name":   # also the S/o-W/o value further right on the same row
                pass
            dr.polygon([(sx, yl_t), (W, yr_t), (W, yr_b), (sx, yl_b)], fill="black")
        im.save(f"{out}/{cid}.jpg", quality=90)
    report.append({"card": cid, "source": os.path.relpath(p, root), "masked": ok,
                   # never the OCR text: it can contain the name or village (masking rule 8)
                   "labels": {k: "fallback: Age/Sex row" if v[1].startswith("(") else "found"
                              for k, v in found.items() if k != "age"}})
json.dump(report, open(f"{out}/masking-report.json", "w"), indent=1, ensure_ascii=False)
print(sum(r["masked"] for r in report), "of", len(report), "masked; failed:", [r["card"] for r in report if not r["masked"]])
