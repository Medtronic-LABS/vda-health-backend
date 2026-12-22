"""Experiment (2026-12-21): keep ONLY the medicine lines, found by a LOCAL vision model (Qwen3-VL via Ollama).

Masking by finding identity failed on other clinics' cards: a handwritten name without a label is not found, so it is
left (18 of 63 and 2 of 25 Kaggle photos leaked). This method turns it around: the local model finds the MEDICINE
lines; only the band from the top of the first to the bottom of the last is kept; everything above (patient details,
letterhead) and below (signature, footer) is cut away. Then two checks on the band, any doubt = not sent:
  - local OCR (RapidOCR, English + Devanagari): identity words, mobile numbers, a word from the Indian names list
  - the local model: "can a person be identified in this image?"
Nothing leaves the machine: Ollama on 127.0.0.1, the rest in the app image with --network none.

  prep  (app image)   resize (long side 1288, multiples of 28)                 -> <out>/prep/<name>.jpg
  ask   (Mac python)  medicine-line boxes from the model                         -> <out>/lines/<name>.json
  cut   (app image)   band crop + OCR check                                       -> <out>/band/<name>.jpg, <out>/cut.json
  judge (Mac python)  the model looks at each band                                -> <out>/judge/<name>.json
  final (Mac python)  sent = band exists, OCR check clean, judge says no person    -> <out>/final.json

docker run --rm --network none -v <photos>:/in:ro -v <out>:/out -v "$PWD/app":/app/app:ro -v "$PWD/config":/app/config:ro \
  -v "$PWD/tools":/app/tools:ro --entrypoint python sehat-saathi-rag-poc-app /app/tools/vlm_keep.py prep /in /out
python3 tools/vlm_keep.py ask <out> qwen3-vl:8b
docker run ... /app/tools/vlm_keep.py cut /in /out
python3 tools/vlm_keep.py judge <out> qwen3-vl:8b
python3 tools/vlm_keep.py final <out>
"""
import base64
import json
import os
import re
import sys
import time
import urllib.request

MAX_SIDE = 1288
LINES_PROMPT = (
    "This is a photo of a doctor's prescription. Find every line that prescribes a medicine: the medicine name with "
    "its strength, dose, how often and for how long (one box per medicine line; include a dose or instruction line "
    "written directly under it). Do not include the patient's details, the doctor's or hospital's name, the "
    "diagnosis, tests, advice or the signature. Output JSON only: {\"lines\": [{\"bbox_2d\": [x1, y1, x2, y2]}]} with "
    "coordinates normalised to 0-1000 (x from the left edge, y from the top edge). If there is no medicine, "
    "output {\"lines\": []}.")
JUDGE_PROMPT = (
    "This image is a cut-out strip of a medical prescription. Can any specific PERSON who is the patient be "
    "identified from what is readable: a person's name (first name or surname, printed or handwritten, with or "
    "without Mr/Mrs/Ms), a relative's name, an address or village, a phone number, a date of birth, or a patient "
    "ID / registration / hospital number? Medicine names, doses, dates of the visit and a doctor's signature do not "
    "count. Answer JSON only: {\"person_identifiable\": true or false, \"what\": \"name|address|phone|id|dob|none\"}.")
PAD = 0.012          # extra band height above and below, as a share of the photo height


def _ollama(model, img_path, prompt, host="127.0.0.1:11434"):
    body = {"model": model, "stream": False, "think": False, "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [{"role": "user", "content": prompt,
                          "images": [base64.b64encode(open(img_path, "rb").read()).decode()]}]}
    req = urllib.request.Request(f"http://{host}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    out = json.load(urllib.request.urlopen(req, timeout=600))
    txt = out["message"]["content"].strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt).strip()          # the model wraps its JSON in a code fence
    try:
        data = json.loads(txt)
    except ValueError:
        m = re.search(r"\{.*\}|\[.*\]", txt, re.S)
        data = json.loads(m.group(0)) if m else {}
    return {"lines": data} if isinstance(data, list) else data


def prep(src, out):
    import cv2
    os.makedirs(f"{out}/prep", exist_ok=True)
    for f in sorted(os.listdir(src)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        img = cv2.imread(f"{src}/{f}")
        if img is None:
            continue
        h, w = img.shape[:2]
        s = MAX_SIDE / max(h, w)
        nw, nh = max(28, round(w * s / 28) * 28), max(28, round(h * s / 28) * 28)
        cv2.imwrite(f"{out}/prep/{os.path.splitext(f)[0]}.jpg", cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA),
                    [cv2.IMWRITE_JPEG_QUALITY, 92])


def ask(out, model):
    os.makedirs(f"{out}/lines", exist_ok=True)
    for f in sorted(os.listdir(f"{out}/prep")):
        target = f"{out}/lines/{f[:-4]}.json"
        if os.path.exists(target):
            continue
        t = time.time()
        try:
            res = _ollama(model, f"{out}/prep/{f}", LINES_PROMPT)
        except Exception as e:  # noqa: BLE001 - recorded
            res = {"error": f"{type(e).__name__}: {e}"[:200]}
        res["_seconds"] = round(time.time() - t, 1)
        json.dump(res, open(target, "w"))
        print(f, len(res.get("lines") or []), "lines", res["_seconds"], "s", res.get("error", ""), flush=True)


def _boxes(res):
    out = []
    for ln in res.get("lines") or []:
        b = ln.get("bbox_2d") if isinstance(ln, dict) else None
        if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
            x1, y1, x2, y2 = (max(0.0, min(1000.0, float(v))) / 1000 for v in b)
            if y2 > y1 and x2 > x1:
                out.append((x1, y1, x2, y2))
    return out


def cut_hull(src, out):
    """Variant (2026-12-21): one rectangle from the first to the last medicine box, only as wide as the boxes and with
    no extra height. Drops margins (k107) and half-lines above / below (k013, k026) like cut_boxes, but keeps the dose
    lines between medicines (cut_boxes lost 25% of lines)."""
    return cut_boxes(src, out, hull=True)


def cut_boxes(src, out, pad_x=0.015, pad_y=0.004, hull=False):
    """Variant (2026-12-21): keep ONLY the medicine-line boxes; everything else is painted white. The full-width band
    kept a name in the right margin (k107) and half-lines above / below its edges (k013, k026)."""
    import cv2
    import numpy as np
    sys.path.insert(0, "/app")
    from app.privacy import photo
    from app.privacy.names import has_name
    sub = "hull" if hull else "boxes"
    os.makedirs(f"{out}/{sub}", exist_ok=True)
    rep = {}
    for f in sorted(os.listdir(src)):
        name = os.path.splitext(f)[0]
        p = f"{out}/lines/{name}.json"
        if not os.path.exists(p):
            continue
        img = cv2.imread(f"{src}/{f}")
        if img is None:
            rep[name] = {"reasons": ["unreadable_file"]}
            continue
        H, W = img.shape[:2]
        bx = _boxes(json.load(open(p)))
        if not bx:
            rep[name] = {"reasons": ["no_medicine_lines"]}
            continue
        keep = np.zeros((H, W), np.uint8)
        if hull:
            bx = [(min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx))]
            pad_y = 0.0
        for x1, y1, x2, y2 in bx:
            keep[int(max(0, (y1 - pad_y) * H)):int(min(H, (y2 + pad_y) * H)),
                 int(max(0, (x1 - pad_x) * W)):int(min(W, (x2 + pad_x) * W))] = 1
        out_img = np.full_like(img, 255)
        out_img[keep == 1] = img[keep == 1]
        ys = np.where(keep.any(axis=1))[0]
        out_img = out_img[ys.min():ys.max() + 1, :]
        reasons = []
        from app.privacy.strips import _lines
        for kind in ("en", "hi"):
            boxes = photo._ocr(out_img, kind)
            if photo.identity_in(boxes):
                reasons.append("identity_words_or_phone")
            if any(has_name(ln["text"]) for ln in _lines(boxes)):
                reasons.append("name_from_list")
        cv2.imwrite(f"{out}/{sub}/{name}.jpg", out_img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        rep[name] = {"lines": len(bx), "reasons": sorted(set(reasons))}
    json.dump(rep, open(f"{out}/cut_{sub}.json", "w"), indent=1)
    print("sent", sum(not v["reasons"] for v in rep.values()), "of", len(rep))


def cut(src, out):
    import cv2
    sys.path.insert(0, "/app")
    from app.privacy import photo
    from app.privacy.names import has_name
    os.makedirs(f"{out}/band", exist_ok=True)
    rep = {}
    for f in sorted(os.listdir(src)):
        name = os.path.splitext(f)[0]
        p = f"{out}/lines/{name}.json"
        if not os.path.exists(p):
            continue
        img = cv2.imread(f"{src}/{f}")
        if img is None:
            rep[name] = {"reasons": ["unreadable_file"]}
            continue
        H, W = img.shape[:2]
        bx = _boxes(json.load(open(p)))
        if not bx:
            rep[name] = {"reasons": ["no_medicine_lines"]}
            continue
        y0 = int(max(0, (min(b[1] for b in bx) - PAD) * H))
        y1 = int(min(H, (max(b[3] for b in bx) + PAD) * H))
        if y1 - y0 < 0.03 * H:
            rep[name] = {"reasons": ["band_too_small"]}
            continue
        band = img[y0:y1, :]
        reasons = []
        for kind in ("en", "hi"):
            for _b, t in photo._ocr(band, kind):
                flat = re.sub(r"[\s-]", "", t)
                if photo.is_identity_text(t):
                    reasons.append("identity_words_or_phone")
                elif has_name(t):
                    reasons.append("name_from_list")
        cv2.imwrite(f"{out}/band/{name}.jpg", band, [cv2.IMWRITE_JPEG_QUALITY, 92])
        rep[name] = {"lines": len(bx), "band": [round(y0 / H, 3), round(y1 / H, 3)], "reasons": sorted(set(reasons))}
        print(name, rep[name], flush=True)
    json.dump(rep, open(f"{out}/cut.json", "w"), indent=1)


def judge(out, model):
    os.makedirs(f"{out}/judge", exist_ok=True)
    for f in sorted(os.listdir(f"{out}/band")):
        target = f"{out}/judge/{f[:-4]}.json"
        if os.path.exists(target):
            continue
        try:
            res = _ollama(model, f"{out}/band/{f}", JUDGE_PROMPT)
        except Exception as e:  # noqa: BLE001
            res = {"error": str(e)[:200]}
        json.dump(res, open(target, "w"))
        print(f, res, flush=True)


def final(out):
    cutrep = json.load(open(f"{out}/cut.json"))
    res = {}
    for name, r in cutrep.items():
        reasons = list(r.get("reasons", []))
        jp = f"{out}/judge/{name}.json"
        if not reasons and os.path.exists(jp):
            j = json.load(open(jp))
            if j.get("error") or j.get("person_identifiable") is not False:
                reasons.append("judge_person_identifiable")
        res[name] = {"send": not reasons, "reasons": reasons}
    json.dump(res, open(f"{out}/final.json", "w"), indent=1)
    sent = [n for n, v in res.items() if v["send"]]
    print(f"sent {len(sent)} of {len(res)}")
    print(" ".join(sent))


if __name__ == "__main__":
    cmd = sys.argv[1]
    {"prep": lambda: prep(sys.argv[2], sys.argv[3]), "ask": lambda: ask(sys.argv[2], sys.argv[3]),
     "cut": lambda: cut(sys.argv[2], sys.argv[3]), "cut_boxes": lambda: cut_boxes(sys.argv[2], sys.argv[3]),
     "cut_hull": lambda: cut_hull(sys.argv[2], sys.argv[3]), "judge": lambda: judge(sys.argv[2], sys.argv[3]),
     "final": lambda: final(sys.argv[2])}[cmd]()
