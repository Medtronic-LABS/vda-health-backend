"""Masking without a known card layout and without an "Rx" line (built 2026-12-18, rule 11).

The earlier fallback for unknown cards cropped below the "Rx" line; a card without "Rx" (or where OCR missed it) was
not sent. This method finds where the PRESCRIPTION BODY starts from what is written, not from the printed form:

  1. Local OCR (English and Devanagari) -> text lines (tilt-aware).
  2. Each line is marked:
       identity: identity words ("Name", "S/o", "Address", "Mobile", "नाम", "पता" ...), a mobile number, a title before
                 a name ("Mr", "Smt", "Shri" ...), an age/sex pattern ("45 y / M"), or (when given) one of the
                 patient's own details from the profile (name, relative, village, phone; fuzzy, OCR gets letters wrong)
       medicine: a form (Tab, Cap, Syp, Inj ...) or a strength (5 mg, 10 ml ...)
       clinical: medicine, frequency (OD, BD, 1-0-1), duration (x 5 days), diagnosis words
  3. The body starts at the first medicine line that has at least one more clinical line just after it (one stray
     word in a clinic's header is not enough). If an identity line sits below that point in the upper part of the
     photo, the start moves below it (the "medicine" was in the header). A line holding only "Rx" / "Adv" counts as
     the start, and masking runs to just below it (some doctors write the name on the Rx line).
  4. Everything above the start is blacked out across the full width. Identity lines further down are blacked out too.
  5. Check: read the result again; no identity line and none of the patient's details may be found. Otherwise not
     sent, and the ANM/MO enters the medicines by hand.

mask_body(img, known=()) -> (masked image or None, report)     report has no OCR text
"""

import re
from typing import Any

from .names import has_name
from .photo import ID_HINT, PHONE, RX, Image, OcrResult, _norm, _ocr
from .strips import CLINICAL, FORM, UNIT, _lines, _mentions

MED = re.compile(f"{FORM}|{UNIT}", re.I)
TITLE = re.compile(
    r"\b(mr|mrs|ms|miss|smt|shri|sh|sri|kum|km|master|baby|mst|md)\b\.?\s+[a-z]{3,}"
    r"|श्री|श्रीमती|कुमारी",
    re.I,
)
AGE_SEX = re.compile(
    r"\b\d{1,3}\s*(y|yr|yrs|years?|m|mon|months?|d)?\s*[/,\\|]\s*(m|f|male|female)\b"
    r"|\b(m|f|male|female)\s*[/,\\|]\s*\d{1,3}\s*(y|yr|yrs|years?)?\b",
    re.I,
)
UPPER = 0.6  # an identity line in the upper 60% of the photo is never left below a masked area
PAD = 0.3  # extra height around a blacked-out line, in line heights


def _ident(text: str, known: tuple[str, ...], names: bool = False) -> bool:
    flat = re.sub(r"[\s-]", "", text)
    return bool(
        ID_HINT.search(text)
        or PHONE.search(flat)
        or TITLE.search(text)
        or AGE_SEX.search(text)
        or _mentions(text, known)
        or (names and has_name(text))
    )


def _listed_medicine(text: str) -> bool:
    """A word of 5+ letters that is a medicine name in the Indian medicine list (and not a person's name)."""
    from ..catalogue import _index
    from .names import names as _names

    known_meds = _index()[0]
    return any(w in known_meds and w not in _names() for w in re.findall(r"[a-z]{5,}", text.lower()))


def _mark(lines: list[dict[str, Any]], known: tuple[str, ...], names: bool = False) -> list[dict[str, Any]]:
    for ln in lines:
        t = ln["text"]
        ln["identity"] = _ident(t, known, names)
        ln["rx_only"] = bool(RX.match(_norm(t)))
        ln["medicine"] = (bool(MED.search(t)) or (names and _listed_medicine(t))) and not ln["identity"]
        ln["clinical"] = (bool(CLINICAL.search(t)) or ln["rx_only"]) and not ln["identity"]
    return lines


def _start(lines: list[dict[str, Any]], img_h: int) -> tuple[int | None, float] | None:
    """Index and y of the body start, or None."""
    floor = -1.0  # body may not start above this y
    for _ in range(3):  # a start inside the header is moved below its identity lines
        cand = None
        for i, ln in enumerate(lines):
            if ln["top"] <= floor:
                continue
            if ln["rx_only"]:
                cand = (i, ln["bot"] + 0.15 * ln["h"])
                break
            if ln["medicine"] and sum(li["clinical"] for li in lines[i + 1 : i + 6]) >= 1:
                cand = (i, ln["top"] - PAD * ln["h"])
                break
        if cand is None:
            return None
        later_ident = [li for li in lines[cand[0] :] if li["identity"] and li["cy"] < img_h * UPPER]
        if not later_ident:
            return cand
        floor = max(li["bot"] for li in later_ident)
    return None


def _x0(ln: dict[str, Any], known: tuple[str, ...] = (), names: bool = False) -> int:
    """Where to start blacking out an identity line: at its first word that looks like identity (a printed
    "Consultant ... Regn No" line read together with medicines on its left, k124), else at the line's start."""
    xs = [i["x0"] for i in ln["items"] if _ident(i["text"], known, names)]
    return int(max(0, (min(xs) if xs else min(i["x0"] for i in ln["items"])) - ln["h"]))


def mask_body(
    img: Image, known: tuple[str, ...] = (), boxes_en: OcrResult | None = None, names: bool = False
) -> tuple[Image | None, dict[str, Any]]:
    """names=True: a word from the Indian names list also marks a line as identity (other clinics' cards)."""
    img_h, _img_w = img.shape[:2]
    boxes_en = boxes_en if boxes_en is not None else _ocr(img, "en")
    lines = _mark(_lines(boxes_en), known, names)
    hi = _mark(_lines(_ocr(img, "hi")), known, names)  # Hindi labels and names; used only to find identity lines
    report: dict[str, Any] = {
        "method": "body_start",
        "lines": len(lines),
        "identity_lines": sum(li["identity"] for li in lines),
        "identity_lines_hi": sum(li["identity"] for li in hi),
        "reasons": [],
    }
    upper = [li for li in lines + hi if li["identity"] and li["cy"] < img_h * UPPER]
    if names:  # other clinics' cards (rule 12): ONLY from the first medicine line.
        # Stopping below the last identity label left handwritten names, IDs and addresses under it on 18 of 63
        # Kaggle photos; starting at the first medicine line (below every identity line) left none on 8 (2026-12-21).
        st: tuple[int | None, float] | None = _start(lines, img_h)  # (line index or None, y where masking ends)
        if st is not None and upper and st[1] < max(li["bot"] for li in upper):
            st = None
        report["anchor"] = "first_medicine_only"
    elif upper:  # anchor 1: below the lowest identity line (printed labels read well)
        low = max(upper, key=lambda li: li["bot"])
        st = (None, low["bot"] + PAD * low["h"])
        report["anchor"] = "below_identity"
    else:  # anchor 2 (plain paper, no labels): Rx line or first medicine line
        st = _start(lines, img_h)
        report["anchor"] = "first_medicine"
    if st is not None:  # the printed Rx row: doctors write the name on it (k111, 2026-12-17)
        for ln in lines:
            rx_item = any(RX.match(_norm(i["text"])) for i in ln["items"])
            if (
                rx_item
                and not ln["medicine"]
                and ln["cy"] < img_h * 0.5
                and ln["bot"] + PAD * ln["h"] > st[1]
                and ln["top"] < st[1] + 3 * ln["h"]
            ):
                nxt = min((li["top"] for li in lines if li["cy"] > ln["cy"] + 0.5 * ln["h"]), default=img_h)
                # to below the Rx row, but not into the next line (OCR boxes overlap: k17), and at least
                # over the lower part of the Rx row
                st = (None, max(ln["cy"] + 0.35 * ln["h"], min(ln["bot"] + PAD * ln["h"], nxt)))
                report["rx_row"] = True
    if st is None:
        report["reasons"].append("prescription_body_not_found")
        return None, report
    y0 = int(max(0, st[1]))
    report["start_at"] = round(y0 / img_h, 3)  # share of the photo height above the start (blacked out)
    if y0 > img_h * 0.85:
        report["reasons"].append("body_too_low")
        return None, report
    out = img.copy()
    out[:y0, :] = 0
    hidden = 0
    for ln in lines + hi:  # identity lines inside the body
        if ln["identity"] and ln["bot"] > y0:
            a, b = int(max(y0, ln["top"] - PAD * ln["h"])), int(min(img_h, ln["bot"] + PAD * ln["h"]))
            out[a:b, _x0(ln, known, names) :] = 0  # from where the line starts to the right edge: a value follows its
            # label; medicines on the left of the same rows stay (k124)
            hidden += 1
    report["identity_lines_in_body"] = hidden
    for _round in range(3):  # read again; black out anything identity-like found; at most twice
        after = _mark(_lines(_ocr(out, "en")), known, names) + _mark(_lines(_ocr(out, "hi")), known, names)
        flagged = [li for li in after if li["identity"]]
        if not flagged or _round == 2:
            break
        for ln in flagged:
            out[
                int(max(0, ln["top"] - PAD * ln["h"])) : int(min(img_h, ln["bot"] + PAD * ln["h"])),
                _x0(ln, known, names) :,
            ] = 0
        report["extra_rounds"] = _round + 1
    if flagged:
        report["reasons"].append("identity_text_after")
    if sum(li["cy"] > y0 for li in after) < 3:  # handwriting reads badly; just make sure the body is still there
        report["reasons"].append("too_little_left")
    report["flagged_after"] = [round(li["cy"] / img_h, 2) for li in after if li["identity"]]  # positions only
    return (None if report["reasons"] else out), report
