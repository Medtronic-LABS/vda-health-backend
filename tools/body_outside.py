"""Run the layout-free masking (app/privacy/body.py) on outside photos (public Kaggle set) and make side-by-side
sheets (original | what would be sent) for checking by eye. Only for public test photos, never for patient photos.

docker run --rm --network none -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app sehat-saathi-rag-poc-app \
  python /app/tools/body_outside.py /in /out
"""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, "/app")
from app.privacy import body, photo  # noqa: E402


def thumb(img, h=700):
    return cv2.resize(img, (int(img.shape[1] * h / img.shape[0]), h))


def main(src, out, mode="body"):
    os.makedirs(f"{out}/pairs", exist_ok=True)
    rep = {}
    for f in sorted(os.listdir(src), key=lambda x: (len(x), x)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        k = os.path.splitext(f)[0]
        img = photo.decode(open(f"{src}/{f}", "rb").read())
        if mode == "gateway":                      # the whole gateway, as the app runs it (unknown card: crop below Rx)
            g = photo.mask(open(f"{src}/{f}", "rb").read())
            res, r = (photo.decode(g["image"]) if g["image"] else None), dict(g["report"])
        else:
            res, r = body.mask_body(img)
            r = {k2: v for k2, v in r.items()}
        r["decision"] = "send" if res is not None else "do_not_send"
        r["layout"] = photo._layout(photo._ocr(img), img.shape[0])
        rep[k] = r
        if res is not None:                        # full-size copy of what would be sent (for the vision-model judge)
            os.makedirs(f"{out}/masked", exist_ok=True)
            cv2.imwrite(f"{out}/masked/{k}.jpg", res, [cv2.IMWRITE_JPEG_QUALITY, 90])
        right = res if res is not None else np.full_like(img, 200)
        if res is None:
            cv2.putText(right, "NOT SENT", (30, img.shape[0] // 2), cv2.FONT_HERSHEY_SIMPLEX, img.shape[1] / 400, (0, 0, 255), 6)
        pair = np.hstack([thumb(img), np.full((700, 12, 3), 255, np.uint8), thumb(right)])   # a crop is scaled to the same height
        cv2.putText(pair, k, (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3)
        cv2.imwrite(f"{out}/pairs/{k}.jpg", pair, [cv2.IMWRITE_JPEG_QUALITY, 80])
        print(k, r["decision"], r["reasons"], r.get("method"), r.get("anchor"), r.get("start_at"), flush=True)
    json.dump(rep, open(f"{out}/report.json", "w"), indent=1, default=float)


if __name__ == "__main__":
    main(*sys.argv[1:4])
