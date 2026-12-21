"""Experiment (2026-12-18): can a LOCAL vision-language model (Qwen2.5-VL via Ollama) find patient identity on a
prescription photo by meaning (a name written without a label, a name inside a certificate), where OCR rules fail?

Nothing leaves this machine: Ollama runs locally. Three steps, because the Mac's Python has no image library:
  prep  (in the app image)  resize to a known size (sides multiples of 28, long side <= 1092) -> <out>/prep/
  ask   (Mac python)        ask the model for boxes of patient identity -> <out>/vlm/<name>.json
  draw  (in the app image)  draw the boxes on the photo (red) -> <out>/drawn/ and review sheets <out>/sheet*.jpg

docker run --rm -v <photos>:/in:ro -v <out>:/out -v "$PWD/tools":/app/tools sehat-saathi-rag-poc-app \
  python /app/tools/vlm_identity.py prep /in /out
python3 tools/vlm_identity.py ask <out> qwen2.5vl:7b
docker run --rm -v <out>:/out -v "$PWD/tools":/app/tools sehat-saathi-rag-poc-app python /app/tools/vlm_identity.py draw /out
"""
import base64
import json
import os
import re
import sys
import time
import urllib.request

PROMPT = (
    "This is a photo of a medical prescription. Find every place where the PATIENT can be identified: the patient's "
    "name (also when it is written without a label, after Mr/Mrs/Ms/Smt, on the Rx line, or inside a sentence such "
    "as a certificate), a relative's name (S/o, D/o, W/o, father, husband), the patient's address, the patient's "
    "phone number, date of birth, and hospital, registration or ID numbers of the patient. Do NOT include the "
    "doctor's or hospital's printed name, address or phone, medicines, doses, or the date of the visit. "
    "Output only JSON: a list of objects {\"bbox_2d\": [x1, y1, x2, y2], \"label\": one of patient_name, relative, "
    "address, phone, dob, id_number}. Coordinates are pixels of this image. If there is none, output [].")
MAX_SIDE = 1092
JUDGE_PROMPT = (
    "This is a prescription photo after masking: parts are blacked out. Is any information that identifies the "
    "PATIENT still readable anywhere in the image: the patient's name (with or without a label, after Mr/Mrs/Ms/Smt, "
    "on the Rx line, inside a sentence or as a signature), a relative's name, the patient's address or village, "
    "phone number, date of birth, or a hospital/registration/ID number of the patient? The doctor's or hospital's "
    "printed name, address and phone, medicines, doses and the date of the visit do NOT count. Answer in JSON.")
JUDGE_SCHEMA = {"type": "object", "required": ["patient_identity_visible", "what"],
                "properties": {"patient_identity_visible": {"type": "boolean"},
                               "what": {"type": "array", "items": {"type": "string"}, "maxItems": 5}}}


def prep(src, out):
    import cv2
    os.makedirs(f"{out}/prep", exist_ok=True)
    for f in sorted(os.listdir(src)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        img = cv2.imread(f"{src}/{f}")
        h, w = img.shape[:2]
        s = MAX_SIDE / max(h, w)
        nw, nh = max(28, round(w * s / 28) * 28), max(28, round(h * s / 28) * 28)
        cv2.imwrite(f"{out}/prep/{os.path.splitext(f)[0]}.jpg", cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA),
                    [cv2.IMWRITE_JPEG_QUALITY, 92])


def ask(out, model, host="127.0.0.1:11434", only=None):
    os.makedirs(f"{out}/vlm", exist_ok=True)
    names = sorted((f for f in os.listdir(f"{out}/prep") if f.endswith(".jpg")), key=lambda x: (len(x), x))
    for f in names:
        k = f[:-4]
        if only and k not in only:
            continue
        target = f"{out}/vlm/{k}.json"
        if os.path.exists(target):
            continue
        body = {"model": model, "stream": False, "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 800},
                "messages": [{"role": "user", "content": PROMPT,
                              "images": [base64.b64encode(open(f"{out}/prep/{f}", "rb").read()).decode()]}]}
        t = time.time()
        try:
            req = urllib.request.Request(f"http://{host}/api/chat", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=900) as r:
                text = json.load(r)["message"]["content"]
            m = re.search(r"\[.*\]", text, re.S)
            boxes = json.loads(m.group(0)) if m else []
            rec = {"boxes": boxes, "seconds": round(time.time() - t, 1)}
        except Exception as e:  # keep going; the failure is recorded
            rec = {"error": f"{type(e).__name__}: {e}"[:200], "seconds": round(time.time() - t, 1)}
        json.dump(rec, open(target, "w"), indent=1)
        print(k, len(rec.get("boxes", [])), "boxes", rec["seconds"], "s", rec.get("error", ""), flush=True)


def judge(out, model, host="127.0.0.1:11434"):
    """Ask one yes/no question per masked image (<out>/prep): is patient identity still readable?
    The answer's 'what' list may contain the readable text: it is stored only in <out>/judge/, never printed."""
    os.makedirs(f"{out}/judge", exist_ok=True)
    for f in sorted((f for f in os.listdir(f"{out}/prep") if f.endswith(".jpg")), key=lambda x: (len(x), x)):
        k = f[:-4]
        target = f"{out}/judge/{k}.json"
        if os.path.exists(target):
            continue
        body = {"model": model, "stream": False, "format": JUDGE_SCHEMA,
                "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 300},
                "messages": [{"role": "user", "content": JUDGE_PROMPT,
                              "images": [base64.b64encode(open(f"{out}/prep/{f}", "rb").read()).decode()]}]}
        t = time.time()
        try:
            req = urllib.request.Request(f"http://{host}/api/chat", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=900) as r:
                rec = json.loads(json.load(r)["message"]["content"])
        except Exception as e:  # keep going; the failure is recorded
            rec = {"error": f"{type(e).__name__}"}
        rec["seconds"] = round(time.time() - t, 1)
        json.dump(rec, open(target, "w"), indent=1)
        print(k, rec.get("patient_identity_visible"), rec["seconds"], "s", rec.get("error", ""), flush=True)


def draw(out):
    import cv2
    import numpy as np
    os.makedirs(f"{out}/drawn", exist_ok=True)
    tiles = []
    for f in sorted(os.listdir(f"{out}/vlm"), key=lambda x: (len(x), x)):
        k = f[:-5]
        rec = json.load(open(f"{out}/vlm/{f}"))
        img = cv2.imread(f"{out}/prep/{k}.jpg")
        for b in rec.get("boxes", []):
            try:
                x1, y1, x2, y2 = [int(v) for v in b["bbox_2d"]]
            except Exception:
                continue
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), 4)
            cv2.putText(img, str(b.get("label", ""))[:12], (x1, max(20, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (0, 0, 255), 2)
        cv2.imwrite(f"{out}/drawn/{k}.jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        s = min(620 / img.shape[1], 800 / img.shape[0])
        t = np.full((800, 620, 3), 255, np.uint8)
        r = cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)))
        t[:r.shape[0], :r.shape[1]] = r
        cv2.putText(t, k, (5, 790), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 0, 0), 3)
        tiles.append(t)
    for i in range(0, len(tiles), 6):
        ts = tiles[i:i + 6] + [np.full((800, 620, 3), 255, np.uint8)] * (6 - len(tiles[i:i + 6]))
        sep = np.full((800, 8, 3), 200, np.uint8)
        rows = [np.hstack([ts[j], sep, ts[j + 1], sep, ts[j + 2]]) for j in (0, 3)]
        cv2.imwrite(f"{out}/sheet{i // 6:02d}.jpg", np.vstack([rows[0], np.full((8, rows[0].shape[1], 3), 200, np.uint8),
                                                               rows[1]]), [cv2.IMWRITE_JPEG_QUALITY, 82])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "prep":
        prep(sys.argv[2], sys.argv[3])
    elif cmd == "ask":
        ask(sys.argv[2], sys.argv[3], only=set(sys.argv[4].split(",")) if len(sys.argv) > 4 else None)
    elif cmd == "judge":
        judge(sys.argv[2], sys.argv[3])
    else:
        draw(sys.argv[2])
