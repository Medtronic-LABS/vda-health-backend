"""Prototype (2026-12-17): keep only the medicine and diagnosis lines of a prescription photo, white out the rest.

The reverse of blacking out identity fields: instead of finding what to hide (and missing a name written in an
unexpected place), find what is clinical and send only that. Works on any card layout, no header needed.

  1. OCR (local) -> text boxes, grouped into lines (tilt-aware).
  2. A line is clinical if it looks like a medicine or a diagnosis (form, strength, frequency, duration, or
     diagnosis words). Lines between two clinical lines are kept too (a dose on the next line). A line with
     identity words or a mobile number is always dropped.
  3. Kept lines stay where they are (full width, so brackets on the right still line up); everything else is
     painted white.
  4. Check: OCR the result; no identity words, no mobile number, and (if given) none of the patient's own details
     (name, village, phone) may be found, allowing small OCR differences. Otherwise: not sent.

keep_clinical(image_bytes, known=("Ramesh Kumar", "9876543210")) -> {"decision", "image", "report"}
"""

import difflib
import re
import time
from typing import Any

import cv2
import numpy as np

from .photo import ID_HINT, PHONE, OcrResult, _norm, _ocr, decode

FORM = (
    r"\b(tab|cap|syp|syr|syrup|inj|oint|gel|drops?|neb|nebuli[sz]ation|mdi|inhaler|rotacap|susp|sachet|lotion|"
    r"cream|powder)\b|\b[tc]\.\s?[a-z]{3}"
)
UNIT = r"\d+(\.\d+)?\s?(mg|mcg|ml|gm|g|iu|units?|%|tsp|puffs?)\b"
FREQ = r"\b(od|bd|tds|tid|qid|hs|sos|odhs|hsod|bbf|bf|ac|pc|stat|prn|daily|once|twice)\b|[0-9x½]\s*[-+]\s*[0-9x½]\s*[-+]\s*[0-9x½]"
DUR = r"\bx\s?\d+\s?(d|days?|dy|m|mt|months?|wks?|weeks?)\b|\b\d+\s?(days?|months?|weeks?)\b"
DIAG = r"\b(k/?c/?o|htn|t2\s?dm|dm|diabet\w*|hypertension|dyslipid\w*|hypothyroid\w*|c/o)\b"  # not the printed "Diagnosis" header
CLINICAL = re.compile("|".join((FORM, UNIT, FREQ, DUR, DIAG)), re.I)


def _lines(boxes: OcrResult) -> list[dict[str, Any]]:
    """Group OCR boxes into text lines: same row if their centres are within half a box height (after tilt)."""
    items = []
    for b, t in boxes:
        h = max(b[3][1] - b[0][1], b[2][1] - b[1][1], 1.0)
        items.append({"box": b, "text": t, "cy": b[:, 1].mean(), "h": h, "x0": b[:, 0].min()})
    items.sort(key=lambda i: i["cy"])
    lines: list[dict[str, Any]] = []
    for it in items:
        for ln in lines:
            if abs(ln["cy"] - it["cy"]) < 0.5 * max(ln["h"], it["h"]):
                ln["items"].append(it)
                ln["cy"] = np.mean([i["cy"] for i in ln["items"]])
                ln["h"] = max(ln["h"], it["h"])
                break
        else:
            lines.append({"items": [it], "cy": it["cy"], "h": it["h"]})
    for ln in lines:
        ln["items"].sort(key=lambda i: i["x0"])
        ln["text"] = " ".join(i["text"] for i in ln["items"])
        ys = np.concatenate([i["box"][:, 1] for i in ln["items"]])
        ln["top"], ln["bot"] = float(ys.min()), float(ys.max())
    return sorted(lines, key=lambda li: li["cy"])


def _identity(text: str) -> bool:
    return bool(ID_HINT.search(text) or PHONE.search(re.sub(r"[\s-]", "", text)))


def _mentions(text: str, known: tuple[str, ...]) -> bool:
    """Does the text contain one of the patient's own details (fuzzy: OCR gets letters wrong)?"""
    t = _norm(text)
    for k in known or ():
        k = _norm(k)
        if len(k) < 4:
            continue
        if k in t:
            return True
        for i in range(0, max(1, len(t) - len(k) + 1)):
            if difflib.SequenceMatcher(None, k, t[i : i + len(k)]).ratio() >= 0.8:
                return True
    return False


def keep_clinical(data: bytes, known: tuple[str, ...] = ()) -> dict[str, Any]:
    started = time.time()
    img = decode(data)
    img_h, _img_w = img.shape[:2]
    lines = _lines(_ocr(img, "en"))
    flags = []
    for ln in lines:
        ident = _identity(ln["text"]) or _mentions(ln["text"], known)
        ln["identity"] = ident
        ln["clinical"] = bool(CLINICAL.search(ln["text"])) and not ident
        flags.append(ln["clinical"])
    idx = [i for i, f in enumerate(flags) if f]
    keep = set(idx)
    if idx:  # the prescription body: everything between the first
        keep |= {i for i in range(idx[0], idx[-1] + 1) if not lines[i]["identity"]}  # and last clinical line
    out = np.full_like(img, 255)
    bands = []
    if idx:  # one block: first clinical line to just below the last
        first, last = lines[idx[0]], lines[idx[-1]]
        prev_bot = max((li["bot"] for li in lines[: idx[0]]), default=-1.0)
        y0 = int(max(0, prev_bot + 1, first["top"] - 0.35 * first["h"]))
        y1 = int(min(img_h, last["bot"] + 1.2 * last["h"]))  # handwriting slopes: room for the end of the last line
        out[y0:y1, :] = img[y0:y1, :]
        bands.append([y0, y1])
        for _i, ln in enumerate(lines):  # identity lines inside the block are whited out again
            if ln["identity"] and ln["bot"] >= y0 and ln["top"] <= y1:
                out[int(max(y0, ln["top"] - 0.2 * ln["h"])) : int(min(y1, ln["bot"] + 0.2 * ln["h"])), :] = 255
    report: dict[str, Any] = {
        "method": "keep_clinical_lines",
        "lines": len(lines),
        "kept": len(keep),
        "clinical": len(idx),
        "identity_lines_dropped": sum(li["identity"] for li in lines),
        "reasons": [],
    }
    if not keep:
        report["reasons"].append("no_clinical_lines_found")
    else:
        after = " ".join(t for _b, t in _ocr(out, "en"))
        if _identity(after):
            report["reasons"].append("identity_text_after")
        if _mentions(after, known):
            report["reasons"].append("patient_details_after")
    report["kept_bands"] = bands
    report["seconds"] = round(time.time() - started, 2)
    ok = not report["reasons"]
    report["decision"] = "send" if ok else "do_not_send"
    jpg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes() if ok else None
    return {"decision": report["decision"], "image": jpg, "report": report}
