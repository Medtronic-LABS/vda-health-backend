"""Evaluate the "keep only clinical lines" prototype (app/privacy/strips.py) on the sample cards.

For each card: medicine lines kept (known line positions from the line-boxes files fall inside a kept strip) and
identity leak (a kept strip overlaps the "Name:" / "Address:" row, found from the printed labels). Originals are
read only by the program; output images in <out>/<set>/cardNN.jpg; no OCR text in the report.

docker run --rm --network none -v <set1>:/rx1:ro -v <set2>:/rx2:ro -v <prescription-test>:/pt:ro -v <out>:/out \
  -v "$PWD/app":/app/app -v "$PWD/tools":/app/tools sehat-saathi-rag-poc-app python /app/tools/strip_eval.py
"""
import json
import os
import sys

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/tools")
from app.privacy import photo, strips  # noqa: E402
from mask_eval import cards  # noqa: E402


def med_boxes(lb):
    out = []
    for x in lb.get("lines", []):
        out.append(x["box"] if isinstance(x, dict) else x)
    return out


def main():
    summary = {"cards": {}, "totals": {}}
    for name, root in (("set1", "/rx1"), ("set2", "/rx2")):
        lbs = json.load(open(f"/pt/{name}/results/line-boxes.json"))
        os.makedirs(f"/out/{name}", exist_ok=True)
        for i, p in enumerate(cards(root), 1):
            cid = f"card{i:02d}"
            data = open(p, "rb").read()
            img = photo.decode(data)
            H, W = img.shape[:2]
            res = strips.keep_clinical(data)
            bands = res["report"]["kept_bands"]
            inside = lambda y: any(a <= y <= b for a, b in bands)
            meds = [b for b in med_boxes(lbs.get(cid, {})) if b]
            kept = sum(inside((b[0] + b[2]) / 2 * H / 1000) for b in meds)
            found = photo._find_labels(photo._ocr(img), H)
            leak = []                                  # a leak = something still visible right of the label on that row
            if res["image"]:
                import cv2
                import numpy as np
                outimg = photo.decode(res["image"])
                for k in ("name", "address"):
                    if k in found:
                        lb = found[k]
                        h = lb[:, 1].max() - lb[:, 1].min()
                        y0, y1 = int(lb[:, 1].min()), int(lb[:, 1].max())
                        x0 = int(lb[:, 0].max() + 0.5 * h)
                        region = cv2.cvtColor(outimg[y0:y1, x0:], cv2.COLOR_BGR2GRAY)
                        if region.size and (region < 200).mean() > 0.01:
                            leak.append(k)
            if res["image"]:
                open(f"/out/{name}/{cid}.jpg", "wb").write(res["image"])
            r = res["report"]
            summary["cards"][f"{name}/{cid}"] = {"decision": r["decision"], "reasons": r["reasons"], "lines": r["lines"],
                                                 "kept": r["kept"], "med_lines": len(meds), "med_kept": kept,
                                                 "identity_rows_kept": leak, "seconds": r["seconds"]}
            print(f"{name}/{cid}", r["decision"], r["reasons"], f"meds {kept}/{len(meds)}", "LEAK" if leak else "", leak, flush=True)
    c = summary["cards"].values()
    summary["totals"] = {"cards": len(c), "send": sum(x["decision"] == "send" for x in c),
                         "med_lines": sum(x["med_lines"] for x in c), "med_kept": sum(x["med_kept"] for x in c),
                         "cards_all_meds_kept": sum(x["med_kept"] == x["med_lines"] for x in c),
                         "identity_rows_kept": sum(bool(x["identity_rows_kept"]) for x in c)}
    json.dump(summary, open("/out/strip-eval.json", "w"), indent=1)
    print(json.dumps(summary["totals"]))


if __name__ == "__main__":
    main()
