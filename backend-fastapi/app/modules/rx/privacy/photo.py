"""Privacy gateway for prescription photos: hide the patient's identity before any AI sees the photo.

OCR (RapidOCR, local, offline) is used only to FIND what to hide, never to read the prescription.
The rules learned on 50 real AIIMS Ballabgarh cards (docs/analysis/prescription-learnings, section 3.6):
  1 every identity field found, or a fallback anchor, or do not send
  2 bands follow the tilt of the photo
  3 after masking, the clinical text must still read the same
  4 bands start where the printed label ends (by its size), not from the OCR text
  5 the name band runs to the right edge (the relative's name is on the same row)
  6 no handwriting may be left next to a band
  7 unknown or Hindi layouts: crop below "Rx" / "Adv"
  8 the report holds only what was done, never the text OCR read
  9 fields are blacked out only on a recognised card layout (LAYOUTS)
 10 any other layout: crop below the Rx line and check the crop
 11 AIIMS cards go through the layout-free method (body.py: black out everything above the lowest identity line /
    the prescription, by position, then identity lines lower down, then check). The default since
    2026-12-29 (label masking, rules 1-6, is kept behind LABELS_FIRST): label masking depends on OCR reading the
    handwriting on the name row, and on 2 of 50 cards a band cut short by a close printed row left the name readable.
    Lower down, a medicine line or a doctor's name is never the patient's identity (unless it holds a mobile number
    or the patient's own details); an identity line is blacked out from its first identity word to the right edge,
    stopping before a medicine on the same rows (on a medicine line: only the identity words); an identity "line"
    taller than 2.5 line heights holds the card back, and a bar covering more than 15% of any medicine line found
    before masking holds it back too (medicine_hidden, measured on the pixels).
    Not used for other layouts: on 75 outside cards it would send, 16 still showed identity, mostly names written
    without a label (2026-12-18).

mask(image_bytes) -> {"decision": "send" | "do_not_send", "image": masked JPEG bytes or None, "report": {...}}
"""

import re
import time
from typing import Any, cast

import cv2
import numpy as np

# An OpenCV image (numpy array, height x width x 3, uint8) and an OCR box (4 corner points, float array).
Image = Any
Box = Any
OcrResult = list[tuple[Box, str]]

_engines: dict[str, Any] = {}


def _engine(kind: str) -> Any:
    """RapidOCR engines, loaded once: 'en' (standard) and 'hi' (Devanagari recognition, reads English too)."""
    if kind not in _engines:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        if kind == "en":
            _engines[kind] = RapidOCR()
        else:
            _engines[kind] = RapidOCR(
                params={
                    "Rec.lang_type": LangRec.DEVANAGARI,
                    "Rec.ocr_version": OCRVersion.PPOCRV5,
                    "Rec.model_type": ModelType.MOBILE,
                }
            )
    return _engines[kind]


def _ocr(img: Image, kind: str = "en") -> OcrResult:
    r = _engine(kind)(img)
    if r is None or r.boxes is None:
        return []
    return [(np.array(b, dtype=float), t) for b, t in zip(r.boxes, r.txts, strict=False)]


def _norm(t: str) -> str:
    return re.sub(r"[\s.:;,_\-|]", "", t.lower())


# ------------------------------------------------------------------ quality check (step 2 of the upload)
MIN_SIDE = 700  # pixels on the short side
BLUR_MIN = 25.0  # variance of the Laplacian on the photo scaled to 1600 px (sharp cards: well above)
DARK_MAX, BRIGHT_MIN = 60, 252  # clean white scans of the AIIMS card average up to 248


def decode(data: bytes) -> Image:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("not an image")
    return img


def quality(img: Image) -> dict[str, Any]:
    """Is the photo good enough to read? Problems: small, dark, bright, blurred (the app asks for a retake)."""
    h, w = img.shape[:2]
    scale = 1600 / max(h, w)
    g = cv2.cvtColor(cv2.resize(img, (int(w * scale), int(h * scale))), cv2.COLOR_BGR2GRAY)
    m = {
        "short_side": min(h, w),
        "brightness": round(float(g.mean()), 1),
        "sharpness": round(float(cv2.Laplacian(g, cv2.CV_64F).var()), 1),
    }
    problems = []
    if m["short_side"] < MIN_SIDE:
        problems.append("too_small")
    if m["brightness"] < DARK_MAX:
        problems.append("too_dark")
    if m["brightness"] > BRIGHT_MIN:
        problems.append("too_bright")
    if m["sharpness"] < BLUR_MIN:
        problems.append("blurred")
    return {"ok": not problems, "problems": problems, "measures": m}


# ------------------------------------------------------------------ finding the identity rows
TOP_ZONE = 0.45  # identity labels are in the top 45% of the AIIMS card
LABELS = {  # normalised OCR text starts with ...
    "name": ("name", "नाम"),
    "address": ("address", "addr", "पता"),
    "age": ("age",),
}
RELATIVE = re.compile(r"(s/?o|d/?o|w/?o|पिता|पति)", re.I)
FORM_LABEL = re.compile(
    r"^(age|sex|agesex|date|opd|opdno|regno|reg|ward|dept|unit|uhid|crno|crhsp|aiims|"
    r"ballabgarh|comprehensive|rural|health|services|project|outpatient|card)"
)  # printed, not identity
BARE_LABELS = {"name", "address", "addr", "नाम", "पता", "age", "sex", "agesex", "date"}
RX = re.compile(r"^(rx|r/?x|adv|advice|सलाह)$", re.I)


def _find_labels(boxes: OcrResult, img_h: int) -> dict[str, Box]:
    found = {}
    for b, t in boxes:
        cy = b[:, 1].mean()
        if cy > img_h * TOP_ZONE:
            continue
        n = _norm(t)
        for key, starts in LABELS.items():
            if key not in found and n.startswith(starts):
                found[key] = b
        if "relative" not in found and RELATIVE.search(t.replace(" ", "")) and len(n) <= 14:
            found["relative"] = b
    return found


def _geom(b: Box) -> tuple[float, float, float, float]:
    """Row geometry of a label box: top-left point, height, tilt (rule 2)."""
    (x0, y0), (x1, y1), _, (_x3, y3) = b
    return x0, y0, max(y3 - y0, b[2][1] - y1), (y1 - y0) / max(x1 - x0, 1.0)


def _flat_y(pt: Any, x0: float, slope: float) -> float:
    """y with the tilt removed, so rows are horizontal."""
    return cast(float, pt[1] - slope * (pt[0] - x0))


def _band(label: Box, img_w: int, start_x: float, boxes: OcrResult, pad: float = 0.35) -> tuple[Any, set[int], bool]:
    """A band along the label's row from start_x (rule 4) to the right edge (rule 5), following the tilt (rule 2).

    It is stretched to cover all handwriting on the row (large writing sticks out of a fixed band), but stops just
    above the next row's text and just below the previous row's. Returns the band and the ids of the boxes on the row.
    """
    x0, y0, h, slope = _geom(label)
    top, bot = y0 - pad * h, y0 + h + pad * h
    row, above, below = [], [], []
    for i, (b, t) in enumerate(boxes):
        if b[:, 0].max() < start_x + 0.3 * h:  # the printed label itself (left of the band) stays visible
            continue
        if FORM_LABEL.match(_norm(t)):  # printed form labels on or near the row are not identity
            continue
        ys = [_flat_y(p, x0, slope) for p in b]
        cy = sum(ys) / 4
        if y0 - 0.4 * h <= cy <= y0 + 0.9 * h:  # centre on the label's own row (not the next printed row)
            row.append((i, min(ys), max(ys)))
        elif cy > y0 + 0.9 * h:
            below.append(min(ys))
        else:
            above.append(max(ys))
    if row:
        top = min(top, min(r[1] for r in row) - 0.1 * h)
        bot = max(bot, max(r[2] for r in row) + 0.1 * h)
    if below:
        bot = min(bot, min(below) - 1)
    if above:
        top = max(top, max(above) + 1)
    # Close rows can stop the band before the row's own writing ends (seen on a Delhi card, 2026-12-17). Measured
    # but not yet used to block: on the AIIMS card it fires on most cards; see the layout check in the backlog.
    cut = any(r[2] > bot + 0.15 * h or r[1] < top - 0.15 * h for r in row)
    pts = [(start_x, top), (img_w, top), (img_w, bot), (start_x, bot)]
    band = np.array([(x, y + slope * (x - x0)) for x, y in pts], dtype=float)
    return band, {r[0] for r in row}, cut


def _plan_bands(
    found: dict[str, Box], img_w: int, boxes: OcrResult
) -> tuple[str | None, list[Any], dict[str, str], set[int], bool]:
    """Bands for the AIIMS card, with fallbacks (rule 1). Returns (method, bands, label status, identity box ids)."""
    status, bands, ident, cut = {}, [], set(), False
    if "address" not in found:
        return None, [], {"address": "missing"}, set(), False
    if "name" in found:
        b = found["name"]
        band, ids, c = _band(b, img_w, b[0][0] + 1.4 * _geom(b)[2], boxes)  # "Name:" is about 1.4 h wide
        status["name"], method = "found", "labels"
    elif "relative" in found:  # the relative's label sits on the name row
        band, ids, c = _band(found["relative"], img_w, 0.0, boxes)  # whole row: the name is left of it
        status["name"], method = "fallback: relative label row", "fallback_relative"
    elif "age" in found:  # name row = the row just above "Age/Sex"
        b = found["age"].copy()
        b[:, 1] -= _geom(b)[2] * 1.05
        band, ids, c = _band(b, img_w, b[0][0] + 1.4 * _geom(b)[2], boxes)
        status["name"], method = "fallback: row above Age/Sex", "fallback_age"
    else:
        return None, [], {"name": "missing", "address": "found"}, set(), False
    bands.append(band)
    ident |= ids
    cut |= c
    a = found["address"]
    band, ids, c = _band(a, img_w, a[0][0] + 1.9 * _geom(a)[2], boxes)  # "Address:" is about 1.9 h wide
    bands.append(band)
    ident |= ids
    cut |= c
    status["address"] = "found"
    return method, bands, status, ident, cut


# ------------------------------------------------------------------ checks after masking (rules 3 and 6)
def _poly_mask(shape: tuple[int, ...], polys: list[Any]) -> Any:
    m = np.zeros(shape[:2], np.uint8)
    for p in polys:
        cv2.fillPoly(m, [p.astype(np.int32)], 1)
    return m


def _inside(pt: Any, poly: Any) -> bool:
    return cv2.pointPolygonTest(poly.astype(np.float32), (float(pt[0]), float(pt[1])), False) >= 0


def _below_bands(b: Box, bands: list[Any]) -> bool:
    """Is box b below the identity rows (the clinical part of the card)?"""
    cx, cy = b[:, 0].mean(), b[:, 1].mean()
    bottom = max(float(np.interp(cx, [p[0][0], p[1][0]], [p[3][1], p[2][1]])) for p in bands)
    return cast(bool, cy > bottom)


def _iou(a: Any, b: Any, shape: tuple[int, ...]) -> float:
    ma, mb = _poly_mask(shape, [a]), _poly_mask(shape, [b])
    inter = (ma & mb).sum()
    return cast(float, inter / max((ma | mb).sum(), 1))


def _similar(a: str, b: str) -> float:
    import difflib

    return difflib.SequenceMatcher(None, a, b).ratio()


def _check(
    img: Image, masked: Image, bands: list[Any], before: OcrResult, ident: set[int], known: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[str]]:
    band_mask = _poly_mask(img.shape, bands)
    reasons = []
    # Rule 3a: no clinical text under a band (on the original OCR boxes below the identity rows).
    covered, body_before = 0, []
    for i, (b, t) in enumerate(before):
        if i in ident or not _below_bands(b, bands) or len(_norm(t)) < 2:
            continue
        body_before.append((b, _norm(t)))
        box = _poly_mask(img.shape, [b])
        if (box & band_mask).sum() / max(box.sum(), 1) > 0.10:
            covered += 1
    after = _ocr(masked)
    # Rule 3b: the clinical lines nearest the bands still read the same on the masked copy (fuzzy: OCR may split
    # handwriting a little differently once the bands are there). Lines far below cannot be changed by a band.
    low = max(max(p[2][1], p[3][1]) for p in bands)
    h0 = abs(bands[-1][3][1] - bands[-1][0][1])
    near = [t for b, t in body_before if b[:, 1].mean() < low + 4 * h0 and len(t) >= 3]
    after_body = [_norm(t) for b, t in after if _below_bands(b, bands)]
    kept = sum(1 for t in near if max((_similar(t, x) for x in after_body), default=0) >= 0.75)
    same = kept / len(near) if near else 1.0
    # Rule 6: nothing written may show in a thin strip just above or just below a band (e.g. the bottom of large
    # handwriting under the name band). Printed form labels are ignored; the next row starts below the strip.
    leftover = 0
    for p in bands:
        bh = abs(p[3][1] - p[0][1])
        for b, t in after:
            n = _norm(t)
            # skip printed labels only when they stand alone: OCR often reads "Name: <patient name>" as one piece of
            # text, and skipping everything that starts with "name" let a typed name through (outside test, 2026-12-17)
            if len(n) < 2 or n in BARE_LABELS or (FORM_LABEL.match(n) and len(n) <= 8):
                continue
            cx, cy = b[:, 0].mean(), b[:, 1].mean()
            if b[:, 0].max() <= p[0][0] + 0.2 * bh:  # left of the band: the printed label, stays visible
                continue
            top = float(np.interp(cx, [p[0][0], p[1][0]], [p[0][1], p[1][1]]))
            bot = float(np.interp(cx, [p[3][0], p[2][0]], [p[3][1], p[2][1]]))
            if top - 0.25 * bh <= cy <= bot + 0.25 * bh:
                leftover += 1
    if covered:
        reasons.append("clinical_text_covered")
    if same < 0.85:
        reasons.append("clinical_text_changed")
    if leftover:
        reasons.append("identity_text_left")
    if _patient_left(after, known):
        reasons.append("patient_details_left")
    checks = {
        "clinical_boxes_covered": covered,
        "near_lines_same": round(same, 3),
        "near_lines": len(near),
        "identity_text_left": leftover,
    }
    return checks, reasons


# ------------------------------------------------------------------ which card is it?
# Fields are blacked out only on a layout the gateway was tested on. Any other card is cropped (rule 7): blacking
# out "Name:" / "Address:" on an unknown form left part of a name readable (Delhi card, outside test 2026-12-17).
LAYOUTS = {
    "aiims_ballabgarh": ("comprehensiveruralhealth", "ballabgarh", "centreforcommunitymedicine", "aiims", "opdcard")
}


OTHER_LAYOUT_BODY = (
    False  # rule 12 OFF: first-medicine masking leaked handwritten names on 2 of 25 Kaggle photos (2026-12-21)
)


def _layout(boxes: OcrResult, img_h: int) -> str:
    top = "".join(_norm(t) for b, t in boxes if b[:, 1].mean() < img_h * 0.35)
    for name, marks in LAYOUTS.items():
        if sum(m in top for m in marks) >= 2:
            return name
    return "unknown"


# ------------------------------------------------------------------ crop fallback (rule 7)
ID_HINT = re.compile(
    r"\b(name|patient|pt\.?\s?name|s/o|d/o|w/o|husband|father|address|addr|mobile|mob|phone|ph\.?\s?no|"
    r"contact|uhid|regn|reg\.?\s?no|mrd|mr\.?\s?no|cr\.?\s?no|ip\.?\s?no|age\s*/\s*sex)\b|नाम|पता|मोबाइल|पिता|पति",
    re.I,
)
PHONE = re.compile(r"(?<!\d)[6-9]\d{9}(?!\d)")
DOCTOR_LABEL = re.compile(
    r"\b(name|signature|sign|regn?\.?\s*no\.?|registration\s*no\.?)\s*(of\s*)?(the\s*)?"
    r"(doct\w*|dr|physician|consultant)\b\.?",
    re.I,
)  # "doct\w*": OCR slips like "Docton"


def is_identity_text(t: str) -> bool:
    """Identity words or a mobile number. Only the exact printed DOCTOR label ("Name of the Doctor", "Signature of the
    Doctor", "Regn. No. of the Doctor") is removed before the check: it is about the doctor, not the patient (Kaggle
    card 60, 2026-12-22). Anything else on the same line is still checked."""
    if PHONE.search(re.sub(r"[\s-]", "", t)):
        return True
    return bool(ID_HINT.search(DOCTOR_LABEL.sub(" ", t)))


def identity_in(boxes: OcrResult) -> bool:
    """Check whole text lines (OCR pieces on the same row joined), so a label split into pieces ("Name" | "of the
    Doctor") is read as one phrase; each line is checked with is_identity_text."""
    from .strips import _lines

    return any(is_identity_text(ln["text"]) for ln in _lines(boxes))


def _crop_below_rx(img: Image, boxes: OcrResult) -> Image | None:
    """Keep only what is below the "Rx" / "Adv" line. The crop starts BELOW that line: some doctors write the
    patient's name on the Rx line itself (outside test, 2026-12-17)."""
    img_h = img.shape[0]
    cands = [b for b, t in boxes if RX.match(_norm(t)) and b[:, 1].mean() > img_h * 0.15]
    if not cands:
        return None
    b = min(cands, key=lambda x: x[:, 1].min())
    h = b[:, 1].max() - b[:, 1].min()
    y = int(min(img_h - 1, b[:, 1].max() + 0.15 * h))
    return img[y:, :]


def _check_crop(crop: Image, known: tuple[str, ...] = ()) -> list[str]:
    """Nothing that looks like identity may be left in a crop: identity words, a mobile number, or the patient's own
    details."""
    reasons = []
    boxes = _ocr(crop)
    if identity_in(boxes):
        reasons.append("identity_text_in_crop")
    if _patient_left(boxes, known):
        reasons.append("patient_details_left")
    return reasons


def _patient_left(boxes: OcrResult, known: tuple[str, ...]) -> bool:
    """The patient's own name, phone or ABHA number (from their profile) still readable on the masked copy, even with
    no label next to it (fuzzy: OCR gets letters wrong). Checked on whole lines and on single pieces of text."""
    if not known:
        return False
    from .strips import _lines, _mentions

    texts = [t for _b, t in boxes] + [ln["text"] for ln in _lines(boxes)]
    return any(_mentions(t, known) for t in texts)


# ------------------------------------------------------------------ the gateway
# Label masking first (rules 1-6) was the default until 2026-12-29: it depends on OCR reading the handwriting on the
# name row, and a close printed row can cut its band short. AIIMS cards now go straight to the layout-free method,
# which blacks out everything above the prescription by position. Kept switchable; no fallback to labels when the
# layout-free method holds a card back (the safer choice: the ANM/MO types it).
LABELS_FIRST = False


def mask(data: bytes, known: tuple[str, ...] = ()) -> dict[str, Any]:
    """known: the patient's own details from their profile (name, phone, ABHA number; pipeline.known_details), matched
    fuzzily: the layout-free method (rule 11) blacks out lines holding them, and every final check refuses a masked
    copy where one is still readable (reason patient_details_left), with or without a label next to it."""
    started = time.time()
    img = decode(data)
    img_h, img_w = img.shape[:2]
    report: dict[str, Any] = {"method": None, "labels": {}, "checks": {}, "reasons": []}
    before = _ocr(img, "en")
    before_en = before
    report["layout"] = layout = _layout(before, img_h)
    found = _find_labels(before, img_h) if layout != "unknown" else {}
    method, bands, status, ident, cut = _plan_bands(found, img_w, before) if found else (None, [], {}, set(), False)
    if method is None and layout != "unknown" and LABELS_FIRST:  # Hindi labels? read again with Devanagari
        before_hi = _ocr(img, "hi")
        found = _find_labels(before_hi, img_h)
        method, bands, status, ident, cut = _plan_bands(found, img_w, before_hi)
        if method is not None:
            before = before_hi
    report["labels"] = status
    out = None
    if method is not None and LABELS_FIRST:
        masked = img.copy()
        for p in bands:
            cv2.fillPoly(masked, [p.astype(np.int32)], (0, 0, 0))
        checks, reasons = _check(img, masked, bands, before, ident, known)
        checks["row_cut_short"] = bool(cut)
        report.update(method=method, checks=checks, reasons=reasons, bands=len(bands))
        if not reasons:
            out = masked
    if out is None and layout != "unknown":  # AIIMS cards: the layout-free method (rule 11), the default since 29 Dec
        from .body import mask_body

        res, rep = mask_body(img, known, boxes_en=before_en)
        report["fallback"] = {
            "method": rep["method"],
            "anchor": rep.get("anchor"),
            "start_at": rep.get("start_at"),
            "reasons": rep["reasons"],
            "label_method": report["method"],
            "label_reasons": report["reasons"],
        }
        if res is not None:
            out = res
            report["method"], report["reasons"] = "body_start", []
        else:
            report["reasons"] = report["reasons"] + rep["reasons"]
    if out is None and layout == "unknown":  # rule 7: keep only the part below Rx / Adv
        crop = _crop_below_rx(img, before)
        if crop is not None:
            report["method"] = "crop_below_rx"
            report["crop_top"] = round(1 - crop.shape[0] / img_h, 4)  # share of the photo cut off at the top (to map
            # positions on the masked copy back to the photo)
            report["reasons"] = _check_crop(crop, known)
            out = None if report["reasons"] else crop
        else:
            report["method"] = "none"
            report["reasons"].append("identity_rows_not_found")
    if out is None and layout == "unknown" and OTHER_LAYOUT_BODY:  # rule 12: layout-free method + names list
        from .body import mask_body

        res, rep = mask_body(img, known, boxes_en=before_en, names=True)
        report["fallback"] = {
            "method": rep["method"],
            "anchor": rep.get("anchor"),
            "start_at": rep.get("start_at"),
            "reasons": rep["reasons"],
            "crop_method": report["method"],
            "crop_reasons": report["reasons"],
        }
        if res is not None:
            out = res
            report["method"], report["reasons"] = "body_start_names", []
    report["seconds"] = round(time.time() - started, 2)
    decision = "send" if out is not None else "do_not_send"
    report["decision"] = decision
    jpg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes() if out is not None else None
    return {"decision": decision, "image": jpg, "report": report}
