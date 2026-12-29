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
  4. Everything above the start is blacked out across the full width (it ends at the identity group at the top; a
     lone identity word further down does not pull it down). Identity lines further down are blacked out from their
     first identity word to the right edge, stopping before a medicine on the same rows (a medicine line: only its
     identity words). A medicine line or a doctor's name is not identity unless it holds a phone number or the
     patient's own details; an identity "line" taller than 2.5 line heights holds the card back.
  5. Check: read the result again; no identity line and none of the patient's details may be found. Otherwise not
     sent, and the ANM/MO enters the medicines by hand. A bar covering more than 15% of a medicine line found before
     masking also holds the card back (medicine_hidden).

mask_body(img, known=()) -> (masked image or None, report)     report has no OCR text
"""

import re
from statistics import median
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
# Doctors', interns' and residents' names and signatures are not the patient's identity (2026-12-29: bars aimed at
# "Dr ..." on the left of a medicine row hid the medicine).
DOCTOR = re.compile(
    r"\bdr\b\.?|\bdoctor|\bintern\b|\bmbbs\b|\bresident\b|\bjr\b|\bsr\b|\bconsultant\b|\bsign(ature)?\b", re.I
)
BIG_BAR = 2.5  # an identity "line" taller than this many median line heights is a block, not a line: hold back
COVERED = 0.15  # a medicine line with more than this share of its area newly blacked out counts as hidden
FOOTER = re.compile(r"organ|donation|helpline|www|orbo|ministry|share\s*your|experience|government|hospital", re.I)
FORM_RE = re.compile(FORM, re.I)


def _strong(text: str, known: tuple[str, ...]) -> bool:
    """A mobile number or one of the patient's own profile details: identity wherever it is."""
    return bool(PHONE.search(re.sub(r"[\s-]", "", text)) or _mentions(text, known))


def _is_medicine(text: str) -> bool:
    """A form or strength (Tab, MDI, 5 mg, 2 puffs ...) or a name in the Indian medicine list."""
    return bool(MED.search(text)) or _listed_medicine(text)


def _identity_line(text: str, known: tuple[str, ...], names: bool = False) -> bool:
    """Identity, except that a medicine line or a doctor's name / signature is never the patient's identity unless it
    also holds a mobile number or one of the patient's own details (2026-12-29: a medicine line under "Adv" and rows
    with a doctor's name were blacked out, hiding medicines)."""
    if _strong(text, known):
        return True
    if _is_medicine(text) or DOCTOR.search(text):
        return False
    return _ident(text, known, names)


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
        ln["identity"] = _identity_line(t, known, names)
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


def _spans(
    ln: dict[str, Any], known: tuple[str, ...] = (), names: bool = False, width: int | None = None
) -> list[tuple[int, int]]:
    """The parts of an identity line to black out. A line without a medicine: from its first identity word to the
    right edge (a value follows its label: an address word after "Address" stayed readable when only the label was
    blacked out, 2026-12-29). A line with a medicine: only its identity words (padded by a line height), so the
    medicine stays readable. When the line is identity only as a whole (an age/sex or phone split over pieces), every
    piece of it that is not a medicine or clinical text."""
    hits = [i for i in ln["items"] if _strong(i["text"], known) or _ident(i["text"], known, names)]
    hits = [i for i in hits if _strong(i["text"], known) or not (_is_medicine(i["text"]) or DOCTOR.search(i["text"]))]
    if not hits:
        hits = [i for i in ln["items"] if not CLINICAL.search(i["text"]) and not DOCTOR.search(i["text"])]
    pad = ln["h"]
    if not hits:
        return []
    if width is not None and not _is_medicine(ln["text"]):
        return [(int(max(0, min(i["box"][:, 0].min() for i in hits) - pad)), width)]
    return [(int(max(0, i["box"][:, 0].min() - pad)), int(i["box"][:, 0].max() + pad)) for i in hits]


def _black_line(
    out: Image,
    ln: dict[str, Any],
    y_min: int,
    known: tuple[str, ...],
    names: bool,
    keep: list[dict[str, Any]] | tuple[()] = (),
) -> None:
    """Black out an identity line. A bar running to the right edge stops before any medicine line (`keep`) it would
    overlap: a doctor's name in the left margin covered a medicine on the same rows (2026-12-29)."""
    img_h, width = out.shape[:2]
    a, b = int(max(y_min, ln["top"] - PAD * ln["h"])), int(min(img_h, ln["bot"] + PAD * ln["h"]))
    for x0, x1 in _spans(ln, known, names, width):
        if x1 == width:
            for m in keep:
                mx = int(min(i["box"][:, 0].min() for i in m["items"]))
                if m is not ln and m["top"] < b and m["bot"] > a and mx > x0:
                    x1 = min(x1, max(x0, mx - int(PAD * m["h"])))
        out[a:b, x0:x1] = 0


GROUP_GAP = 4.0  # identity lines more than this many line heights below the group at the top are not part of it


def _header_group(upper: list[dict[str, Any]], line_h: float) -> dict[str, Any]:
    """The lowest identity line of the group at the top of the card. A lone identity word further down (e.g.
    "Patient ..." in the doctor's notes) does not pull the blacked-out area down to it (it reached 57% of the photo on
    one card, hiding complaints and vitals; 2026-12-29); it is blacked out word by word like any identity in the
    body."""
    group = sorted(upper, key=lambda li: li["top"])
    low = group[0]
    for li in group[1:]:
        if li["top"] - low["bot"] > GROUP_GAP * line_h:
            break
        if li["bot"] > low["bot"]:
            low = li
    return low


def _medicine_line(ln: dict[str, Any]) -> bool:
    """A prescribed medicine line to keep visible: a form (Tab, MDI ...) or a listed medicine name, not the printed
    footer and not a doctor's line (a bare "10 ml" or "%" is not enough)."""
    t = ln["text"]
    return bool((FORM_RE.search(t) or _listed_medicine(t)) and not FOOTER.search(t) and not DOCTOR.search(t))


def _hidden_share(ln: dict[str, Any], blacked: Any) -> float:
    """Share of a line's box that masking blacked out (pixels, not a second OCR reading: handwriting reads differently
    each time, 2026-12-29)."""
    x0 = int(max(0, min(i["box"][:, 0].min() for i in ln["items"])))
    x1 = int(max(i["box"][:, 0].max() for i in ln["items"]))
    area = blacked[int(max(0, ln["top"])) : int(ln["bot"]) + 1, x0 : x1 + 1]
    return float(area.mean()) if area.size else 0.0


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
    elif upper:  # anchor 1: below the lowest identity line of the group at the top (printed labels read well)
        low = _header_group(upper, median([li["h"] for li in lines]) if lines else 1.0)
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
    line_h = median([li["h"] for li in lines]) if lines else 1.0
    medicines = [li for li in lines if li["top"] > y0 and _medicine_line(li)]  # to check they stay visible
    hidden = 0
    for ln in lines + hi:  # identity lines inside the body (see _spans)
        if ln["identity"] and ln["bot"] > y0:
            if ln["h"] > BIG_BAR * line_h:  # one huge "line": would hide a block of the prescription
                report["reasons"].append("identity_block_too_big")
                return None, report
            _black_line(out, ln, y0, known, names, medicines)
            hidden += 1
    report["identity_lines_in_body"] = hidden
    for _round in range(3):  # read again; black out anything identity-like found; at most twice
        after = _mark(_lines(_ocr(out, "en")), known, names) + _mark(_lines(_ocr(out, "hi")), known, names)
        flagged = [li for li in after if li["identity"]]
        if not flagged or _round == 2:
            break
        for ln in flagged:
            if ln["h"] > BIG_BAR * line_h:
                report["reasons"].append("identity_block_too_big")
                return None, report
            _black_line(out, ln, 0, known, names, medicines)
        report["extra_rounds"] = _round + 1
    if flagged:
        report["reasons"].append("identity_text_after")
    if sum(li["cy"] > y0 for li in after) < 3:  # handwriting reads badly; just make sure the body is still there
        report["reasons"].append("too_little_left")
    blacked = (out == 0).all(axis=2) & ~(img == 0).all(axis=2)  # pixels masking turned black
    lost = [m for m in medicines if _hidden_share(m, blacked) > COVERED]
    report["medicine_lines"], report["medicine_lines_lost"] = len(medicines), len(lost)  # counts only
    if lost:  # a medicine read on the photo no longer reads the same on the masked copy (2026-12-29)
        report["reasons"].append("medicine_hidden")
    report["flagged_after"] = [round(li["cy"] / img_h, 2) for li in after if li["identity"]]  # positions only
    return (None if report["reasons"] else out), report
