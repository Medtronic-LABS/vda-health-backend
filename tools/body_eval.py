"""Evaluate the layout-free masking (app/privacy/body.py) on the 50 AIIMS cards, header and card layout ignored.

Per card, measured on the output pixels (not on what the method says it did):
  leak       the handwriting right of the printed "Name:" / "Address:" label is not covered (less than 95% black)
  meds kept  each medicine line (line-boxes.json, from the ground truth work) is less than 20% covered
Run twice: without patient details, and with the patient's name as a profile would give it (simulated: the OCR text
right of the "Name:" label, kept in memory only). No OCR text is written or printed.

docker run --rm --network none -v <set1>:/rx1:ro -v <set2>:/rx2:ro -v <prescription-test>:/pt:ro -v <out>:/out \
  -v "$PWD/app":/app/app -v "$PWD/tools":/app/tools sehat-saathi-rag-poc-app python /app/tools/body_eval.py
"""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/tools")
from app.privacy import body, photo  # noqa: E402
from mask_eval import cards  # noqa: E402


def covered(out, y0, y1, x0, x1):
    reg = cv2.cvtColor(out[max(0, y0):y1, max(0, x0):x1], cv2.COLOR_BGR2GRAY)
    return float((reg <= 8).mean()) if reg.size else 1.0


def name_text(boxes, lab):
    """Text on the label's row, right of it (the simulated profile name)."""
    cy, h, x = lab[:, 1].mean(), np.ptp(lab[:, 1]), lab[:, 0].max()
    parts = [(b[:, 0].min(), t) for b, t in boxes if abs(b[:, 1].mean() - cy) < 0.6 * h and b[:, 0].min() > x - 2]
    txt = " ".join(t for _x, t in sorted(parts))
    for w in ("name", "Name", "NAME", ":"):
        txt = txt.replace(w, " ")
    return [w for w in txt.split() if len(w) >= 4][:3]


MODE = sys.argv[1] if len(sys.argv) > 1 else "body"     # "body" (layout-free method alone) or "gateway"


def main():
    res = {"cards": {}}
    for name, root in (("set1", "/rx1"), ("set2", "/rx2")):
        lbs = json.load(open(f"/pt/{name}/results/line-boxes.json"))
        os.makedirs(f"/out/{name}", exist_ok=True)
        for i, p in enumerate(cards(root), 1):
            cid = f"card{i:02d}"
            img = photo.decode(open(p, "rb").read())
            H, W = img.shape[:2]
            boxes = photo._ocr(img, "en")
            labels = photo._find_labels(boxes, H)
            known = name_text(boxes, labels["name"]) if "name" in labels else []
            row = {}
            variants = (("plain", ()), ("profile", known)) if MODE == "body" else (("plain", ()),)
            for tag, kn in variants:
                if MODE == "body":
                    out, rep = body.mask_body(img, kn, boxes_en=boxes)
                else:                                  # the whole gateway, as the app runs it
                    g = photo.mask(open(p, "rb").read())
                    out = photo.decode(g["image"]) if g["image"] else None
                    rep = {**g["report"], "start_at": (g["report"].get("fallback") or {}).get("start_at"),
                           "identity_lines_in_body": g["report"]["method"]}
                r = {"decision": "send" if out is not None else "do_not_send", "reasons": rep["reasons"],
                     "start_at": rep.get("start_at"), "id_in_body": rep.get("identity_lines_in_body")}
                if out is not None:
                    leak = []
                    for k in ("name", "address", "relative"):
                        if k in labels:
                            lb = labels[k]
                            h = np.ptp(lb[:, 1])
                            if covered(out, int(lb[:, 1].min()), int(lb[:, 1].max()), int(lb[:, 0].max() + 0.5 * h), W) < 0.95:
                                leak.append(k)
                    meds = [b for b in ((x["box"] if isinstance(x, dict) else x) for x in lbs.get(cid, {}).get("lines", [])) if b]
                    kept = sum(covered(out, int(b[0] * H / 1000), int(b[2] * H / 1000), int(b[1] * W / 1000),
                                       int(b[3] * W / 1000)) < 0.2 for b in meds)
                    r.update(leak=leak, meds=len(meds), meds_kept=kept)
                    if tag == "plain":
                        cv2.imwrite(f"/out/{name}/{cid}.jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 85])
                row[tag] = r
            res["cards"][f"{name}/{cid}"] = row
            print(f"{name}/{cid}", {t: (v["decision"], v["reasons"], v.get("leak"), f"{v.get('meds_kept')}/{v.get('meds')}")
                                    for t, v in row.items()}, flush=True)
    tot = {}
    for tag in ("plain", "profile") if MODE == "body" else ("plain",):
        c = [v[tag] for v in res["cards"].values()]
        s = [x for x in c if x["decision"] == "send"]
        tot[tag] = {"cards": len(c), "send": len(s), "cards_with_leak": sum(bool(x["leak"]) for x in s),
                    "med_lines_on_sent": sum(x["meds"] for x in s), "med_lines_kept": sum(x["meds_kept"] for x in s),
                    "reasons": {k: sum(k in x["reasons"] for x in c) for k in sorted({k for x in c for k in x["reasons"]})}}
    res["totals"] = tot
    json.dump(res, open(f"/out/{MODE}-eval.json", "w"), indent=1)
    print(json.dumps(tot, indent=1))


if __name__ == "__main__":
    main()
