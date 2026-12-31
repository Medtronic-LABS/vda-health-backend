"""Fixed reminder rules for prescription lines, approved by Dr. Garima (2026-12-14 and 2026-12-16), extended
2026-12-23 from her review of the outside test and set 2 (22 Dec): stat / IV / IM injections given at the hospital
get no reminder; "continue nebulization" is a home medicine; drops, mouthwash and gum paint have their own units; the
amount is the dose taken each time (never the bottle strength); tick / dash patterns, words ("once a day", "3 times
a day"), "once a week", Hindi instructions, "x 5 days" after a pattern, and the reader's own fields when the written
line does not say; "as early as possible" follow-ups start the next day. Checked: set 1 unchanged (64 lines).

Copied unchanged from docs/analysis/prescription-test/scripts/interpret.py, where they were tested on 50 cards.
Keep the two in step: a rule change is made there first, checked on both sets, then copied here.
"""

import re
from typing import Any

INTERPRET_PROMPT = """You interpret medicine lines from one Indian OPD prescription (already transcribed, written by a doctor).
Turn EACH line into a fixed format for medicine reminders. Interpret only what is written: never add a medicine,
dose, time or duration that is not written, and never use medical knowledge to "correct" anything.

Rules:
- Text in [struck: ...] is crossed out: ignore it. [struck?: ...] means it may be crossed out: list it in "unclear".
- "BD f/b SOS" (f/b = followed by): the medicine is taken regularly (BD) first and then only when needed: kind
  "home" with the BD slots, and "then only when needed" in "unclear" only if the period is not written.
- kind: "history" for medicines the patient is ALREADY taking (e.g. "on T. Amlo", "On medication", "Patient already
  on"); "clinic" for treatment given at the clinic/hospital (nebulisation, IV fluid, infusion, "every 20 mins", a
  "stat" dose, an IV or IM injection); "continue nebulization" is done at home: "home"; "as_needed" for SOS / PRN /
  when needed; otherwise "home".
- slots: tablets (or ml, puffs) per time of day. OD = once a day: {"any": 1}, unless HS (bedtime) is written, then
  {"night": 1} with bedtime true. BD = {"morning": 1, "night": 1}. TDS = {"morning": 1, "afternoon": 1, "night": 1}.
  A pattern like 1-0-1 or 2-1-2 gives morning-afternoon-night amounts and wins over the code. A pattern AGREES with
  the code when the number of non-zero times matches (BD with 1-0-1, OD with 0-1-0, TDS with 1-1-1 are consistent).
  Amounts are in dose_unit units: "5ml" -> 5 (ml), "2 puffs" -> 2 (puff); otherwise 1 tablet unless a pattern says
  more. The amount is what is taken each time, never the strength of the bottle: "Syr X (5ml/100mg) 3ml BD" = 3 ml.
  For history, clinic and as_needed lines, slots is {}.
  Tick or dash patterns: |-|-| = 1-1-1, |-0-| = 1-0-1; "2.5ml - 0 - 2.5ml" = morning 2.5, night 2.5; "3ml - 3ml"
  or "M - N" = morning and night. Words: once a day = OD, twice / 2 times = BD, thrice / 3 times = TDS, QID or
  4 times a day: put "four times a day" in "unclear". Once a week: slots {"any": 1} and "weekly": true.
  Hindi: सुबह = morning, दोपहर = afternoon, शाम / रात = night, "N बार" = N times a day, खाने के बाद = after food,
  खाने से पहले = before food, "N दिन" = N days.
- dose_unit: tablet, ml, puff, application (gel, gum paint, ointment), drop (eye / ear / nasal drops), rinse
  (mouthwash, gargle), or other.
- days: duration in days. "x 30" or "x30d" = 30; 1 month = 30; 1 week = 7; "1-0-1 x 5 days" = 5. A bracket "}" with a duration applies to
  the lines it covers. If no duration is written, null (never guess).
- max_per_day: for as-needed lines with a limit (e.g. "max 3/day"), else null.
- food: "before" or "after" only if written (AC, PC, BF, before/after food, empty stomach), else null. BBF = before
  breakfast: food "before_breakfast", and with OD the slots are {"morning": 1}.
- unclear: list what is contradictory or cannot be interpreted with confidence, in a few words each.

Lines:
{lines}

Return JSON only: {{"lines": [{{"n": 1, "kind": "...", "slots": {{}}, "bedtime": false, "dose_unit": "...",
"days": null, "max_per_day": null, "food": null, "weekly": false, "unclear": []}}, ...]}}"""

# ---------------------------------------------------------------- fixed code rules
UNIT_WORDS = (  # unit of one dose from the form / words on the line (2026-12-23,
    (r"drops?\b|\bgtt", "drop"),  # Dr. Garima: ear drops and mouthwash are not tablets)
    (r"mouth\s*wash|mouthwash|gargle|rinse", "rinse"),
    (r"gum\s*paint|\bgel\b|ointment|\boint\b|cream|lotion|paint", "application"),
)
HINDI_TIMES = (  # Hindi instructions (2026-12-23, Dr. Garima: pilot cards will have them)
    (r"सुबह\s*[-,/]?\s*(और\s*)?शाम", {"morning", "night"}),
    (r"सुबह\s*[-,/]?\s*दोपहर\s*[-,/]?\s*(और\s*)?(शाम|रात)", {"morning", "afternoon", "night"}),
)
WORD_TIMES = (
    ("four times", 4),
    ("4 times", 4),
    ("thrice", 3),
    ("three times", 3),
    ("3 times", 3),
    ("twice", 2),
    ("two times", 2),
    ("2 times", 2),
    ("once", 1),
    ("one time", 1),
    ("1 time", 1),
    ("daily", 1),
)
DURATION = r"(months?|mo\b|mnths?\b|mths?\b|mts?\b|m\b|weeks?|wks?\b|w\b|days?|dys?\b|d\b|दिन|हफ्ते|सप्ताह|महीने|माह)"


def _per_day_from_words(low: str) -> int | None:
    m = re.search(r"(\d)\s*(बार|times?)\b", low) or re.search(r"(\d)\s*बार", low)
    if m:
        return int(m.group(1))
    for w, n in WORD_TIMES:
        if re.search(rf"\b{w}\b", low):
            return n
    return None


def _days(n: int, unit: str) -> int:
    unit = unit or ""
    if unit.startswith("m") or unit in ("महीने", "माह"):
        return n * 30
    if unit.startswith("w") or unit in ("हफ्ते", "सप्ताह"):
        return n * 7
    return n


def _pattern(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Morning-afternoon-night amounts from "1-0-1", "x-x-1", "2.5ml - 0 - 2.5ml", "1/2-1/2-1/2"; two parts
    ("3ml - 3ml", "M - N") = morning and night. None when there is no pattern."""
    num = r"(\d+(?:\.\d+)?(?:/\d)?|½|x)\s*(?:ml|tsp|drops?|puffs?|tab)?"
    m = re.search(rf"(?<![\w.]){num}\s*[-–—]\s*{num}\s*[-–—]\s*{num}(?![\w.])", text)
    if m:
        vals = [_amount(g) for g in m.groups()]
        return dict(zip(("morning", "afternoon", "night"), vals, strict=False)), m.group(0)
    tick = re.search(r"([|0x])\s*-{2,}\s*([|0x])(?:\s*-{2,}\s*([|0x]))?", text)  # "|---|---|", "|---0---|"
    if tick:
        vals = [1 if g == "|" else 0 for g in tick.groups() if g is not None]
        keys = ("morning", "afternoon", "night") if len(vals) == 3 else ("morning", "night")
        return dict(zip(keys, vals, strict=False)), tick.group(0)
    m = re.search(rf"(?<![\w.]){num}\s*[-–—]\s*{num}(?!\s*[-–—]|[\w.]|\s*(?:days?|d\b|months?|weeks?))", text)
    if m and (re.search(r"ml|tsp|drop|puff", m.group(0)) or all("/" in (g or "") or g == "½" for g in m.groups())):
        # "3ml - 3ml" (an amount twice) or "1/2 - 1/2" (two halves) = morning and night
        vals = [_amount(g) for g in m.groups()]
        return {"morning": vals[0], "night": vals[1]}, m.group(0)
    if re.search(r"\bm\s*[-–—]\s*n\b", text):  # "M - N" = morning - night
        return {"morning": 1, "night": 1}, "M-N"
    return None, None


def _amount(g: str) -> float | int:
    g = (g or "").strip()
    if g in ("x", "0", ""):
        return 0
    if g == "½":
        return 0.5
    if "/" in g:
        a, b = g.split("/")
        return round(float(a) / float(b), 2) if float(b) else 0
    v = float(g)
    return int(v) if v == int(v) else v


def _from_fields(fields: dict[str, Any]) -> str:
    """The reader's own fields (prompt v2: pattern, frequency, amount, duration, timing, food) as plain text the
    rules below can use when the written line alone does not say (tick patterns, brackets, words, Hindi)."""
    f = fields or {}
    parts = [str(f.get(k)) for k in ("pattern", "frequency", "timing", "duration") if f.get(k)]
    return " ".join(parts)


def rules(written: str, form: str, fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """written: the line as transcribed; form: tablet, syrup, inhaler, gel, drops, injection ...;
    fields: the reader's fields for the same line (optional, 2026-12-23): used only when the written text does not
    give the times of day, the duration or the amount."""
    fields = fields or {}
    t = re.sub(r"\[struck: [^\]]*\]", " ", written)
    if "[struck:" in written and not re.search(r"[a-z]{3,}", re.sub(r"\(\d+\)|\d+\)", " ", t), re.I):
        return {
            "kind": "crossed_out",
            "shown": False,
            "slots": {},
            "bedtime": False,
            "dose_unit": None,
            "days": None,
            "max_per_day": None,
            "food": None,
            "flags": [],
            "notes": [],
        }
        # the whole line is crossed out: no reminder and not shown after extraction (Dr. Garima, 2026-12-16)
    flags: list[str] = []
    if "[struck?" in t:
        flags.append("a part may be crossed out")
        t = re.sub(r"\[struck\?: ([^\]]*)\]", r"\1", t)
    if "[name unclear]" in t:
        flags.append("medicine name not readable: the ANM/MO confirms it")
    low = t.lower()
    extra = _from_fields(fields).lower()
    form = (form or "").lower()
    r: dict[str, Any] = {
        "kind": "home",
        "slots": {},
        "bedtime": False,
        "dose_unit": None,
        "days": None,
        "max_per_day": None,
        "food": None,
        "flags": flags,
        "notes": [],
    }
    if re.match(r"\s*\(?\s*(on t\.|on medication|patient already on|patient is on)", low):
        r["kind"] = "history"
        return r
    # given once at the hospital: stat doses, IV, IM injections (Dr. Garima, 2026-12-22: emergency room / clinic
    # injections and IV need no reminder). Insulin and other s/c injections taken at home stay home medicines.
    inj = form in ("injection", "injection_infusion") or re.search(r"\binj\b|\binjection\b", low)
    if (
        re.search(r"\bstat\b", low)
        or re.search(r"\bi\.?\s?v\b(?!\w)|\bivf\b|intravenous", low)
        or (inj and re.search(r"\bi\.?\s?m\b(?!\w)|intramuscular", low))
    ):
        r["kind"] = "clinic"
        r["notes"].append("given at the hospital: no reminder")
        return r
    continue_neb = bool(re.search(r"\bcontinue\b", low) and re.search(r"nebuli|\bneb\b", low))
    if not continue_neb and (
        form in ("nebulisation", "iv_fluid", "injection_infusion")
        or re.search(r"every \d+ min|iu/kg/hr|nacl|neb\.", low)
    ):
        r["kind"] = "clinic"
        return r
    r["dose_unit"] = {
        "syrup": "ml",
        "suspension": "ml",
        "inhaler": "puff",
        "gel": "application",
        "drops": "drop",
        "drop": "drop",
        "mouthwash": "rinse",
        "gum paint": "application",
        "ointment": "application",
        "cream": "application",
    }.get(form, "tablet")
    for pat_, unit in UNIT_WORDS:
        if re.search(pat_, low):
            r["dose_unit"] = unit
            break
    if continue_neb:
        r["dose_unit"] = "other"
        r["notes"].append("nebulisation at home")
    # TB course (Dr. Garima, 2026-12-16): the ANM/MO sets the reminders. The reader's name counts too: a course read as
    # two phase lines ("ATT 2m HRZE" / "4m (intensive phase)") keeps the flag on both (set 2, 2026-12-30).
    if re.search(r"\batt\b|hrze", low + " " + str((fields or {}).get("name") or "").lower()):
        r["kind"] = "anm_sets"
        flags.append("TB treatment course: the ANM/MO sets the reminders")
        return r
    if (form == "inhaler" or re.search(r"\b(mdi|inhaler|rotacap)", low)) and re.search(r"\d\s*mg\b", low):
        flags.append("unit written as mg for an inhaler (usually mcg): the ANM/MO confirms")  # Dr. Garima, 2026-12-16
    sos = bool(re.search(r"\b(sos|prn)\b", low))
    followed_by = bool(re.search(r"\bf/b\b|followed by", low))
    weekly = bool(re.search(r"once a week|once weekly|\bweekly\b|per week|हफ्ते में एक|सप्ताह में एक", low + " " + extra))
    code = None
    for c, n in (("qid", 4), ("qds", 4), ("tds", 3), ("tid", 3), ("bd", 2), ("bid", 2)):
        if re.search(rf"\b{c}\b", low):
            code = n
            break
    if code is None and re.search(r"\bod|odhs|hsod|\bhs\b", low):
        code = 1  # "HS" alone = once a day at bedtime (set 2)
    r["bedtime"] = bool(re.search(r"hs", low.replace("hsp", "")) and re.search(r"\bhs|odhs|hsod|od hs", low))
    # amount per dose: the reader's "amount" (prompt v2) first; never a bottle strength in brackets ("(5ml/100mg)")
    plain = re.sub(r"\([^)]*/[^)]*\)", " ", low)
    puffs = re.search(r"(\d+)\s*puffs?", plain)
    tsp = re.search(r"(\d+(?:\.\d+)?)\s*tsp", plain)
    drops = re.search(r"(\d+)\s*drops?", plain)
    if tsp:
        r["dose_unit"] = "tsp"
    ml = re.search(r"(\d+(?:\.\d+)?)\s*ml", plain)
    units = re.search(r"(\d+(?:\.\d+)?)\s*(?:units?|iu)\b", plain + " " + str(fields.get("amount") or "").lower())
    if units:  # insulin "10 Unit": the dose is 10 units (synthetic cards, 2026-12-28)
        r["dose_unit"] = "unit"
    famt = re.search(r"(\d+(?:\.\d+)?)", str(fields.get("amount") or ""))
    # half a tablet ("25mg 1/2 OD", "½"): the reader's amount, or a lone fraction on the line (2026-12-28)
    tab_amt = re.fullmatch(
        r"(\d+/\d+|½|\d+(?:\.\d+)?)\s*(?:tabs?|tablets?)?", str(fields.get("amount") or "").strip().lower()
    )
    lone_half = re.search(r"(?<![\w/.\-])(1/2|½)(?![\w/.\-])", plain)
    amount = (
        float(units.group(1))
        if units
        else int(puffs.group(1))
        if puffs
        else float(tsp.group(1))
        if tsp
        else float(ml.group(1))
        if ml and r["dose_unit"] in ("ml", "tablet") and not drops
        else int(drops.group(1))
        if drops and r["dose_unit"] == "drop"
        else float(famt.group(1))
        if famt and r["dose_unit"] != "tablet"
        else _amount(tab_amt.group(1))
        if tab_amt and r["dose_unit"] == "tablet" and 0 < _amount(tab_amt.group(1)) <= 4
        else 0.5
        if lone_half and r["dose_unit"] == "tablet"
        else 1
    )
    if ml and r["dose_unit"] == "tablet" and form not in ("tablet", "capsule", ""):
        r["dose_unit"] = "ml"
    if amount == int(amount):
        amount = int(amount)
    if sos and followed_by and code:
        sos = False  # "BD f/b SOS": regular reminders first, then only when needed
        r["notes"].append("then only when needed (SOS)")
    slots, pat_text = _pattern(low)
    if slots is None and code is None and not sos:
        slots, pat_text = _pattern(extra)  # tick or dash pattern the reader turned into "1-1-1"
    if slots is not None and r["dose_unit"] != "tablet" and all(v in (0, 1) for v in slots.values()) and amount != 1:
        slots = {k: (amount if v else 0) for k, v in slots.items()}  # "|-0-|" with "2.5 ml": 2.5 ml each time
    words = None
    if code is None and slots is None:
        words = _per_day_from_words(low) or _per_day_from_words(extra)
        for hp, times in HINDI_TIMES:
            if re.search(hp, low + " " + extra):
                slots = {k: amount for k in ("morning", "afternoon", "night") if k in times}
                break
        if slots is None and re.search(r"रात\s*(को|में)?", low + " " + extra) and words in (None, 1):
            slots = {"night": amount}
            r["bedtime"] = True
    if sos:
        r["kind"] = "as_needed"
        mx = re.search(r"max\s*(\d+)", low)
        r["max_per_day"] = int(mx.group(1)) if mx else None
        if code:
            flags.append("both a regular frequency and SOS")
    elif weekly:
        r["slots"] = {"any": amount}
        r["every_days"] = 7
        r["notes"].append("once a week")  # DRAFT wording for Dr. Garima
    elif slots is not None:
        r["slots"] = {k: v for k, v in slots.items() if v}
        n_pat = len(r["slots"])
        if code and code != n_pat:
            flags.append(f"code says {code} times a day, pattern {pat_text} says {n_pat}")
    elif code == 1 or words == 1:
        bbf = bool(re.search(r"\bbbf\b", low))  # BBF = before breakfast (Dr. Garima, 2026-12-16)
        r["slots"] = {"night": amount} if r["bedtime"] else {"morning": amount} if bbf else {"any": amount}
    elif code == 2 or words == 2:
        r["slots"] = {"morning": amount, "night": amount}
        if re.search(r"\bbbf\b", low):
            flags.append("BBF (before breakfast) with BD: the ANM/MO confirms which dose is before breakfast")
    elif code == 3 or words == 3:
        r["slots"] = {"morning": amount, "afternoon": amount, "night": amount}
    elif code == 4 or words == 4:
        flags.append("four times a day: slots need a decision")
    else:
        flags.append("no frequency written")
    d = (
        re.search(rf"(?:\bx|×|\}}|\bfor)\s*(\d+)\s*{DURATION}?", low)
        or re.search(rf"\s[-–]\s*(\d+)\s*{DURATION}", low)
        or re.search(r"\b(\d+)\s*(months?|weeks?|days?)\b", low)
        or re.search(rf"(\d+)\s*{DURATION}", low[-14:])
    )
    if not d and re.search(r"\b(a|one)\s+month\b", low):
        d = re.match(r"(1)(month)", "1month")
    if d and not (d.group(2) or "") and re.search(r"\bx\s*\d+\s*[-–]", low):
        d = None  # "x 1-0-1" is not a duration
    if d and not (d.group(2) or "") and re.search(r"(?<![\d\-–.])[0-4½]\s*[x×]\s*[0-4½](?![\d.])", low):
        # "1 x 1 x 1" / "1 x 1" is a dose pattern (synthetic cards, 2026-12-28): use a duration with a unit, if any
        d = re.search(r"\b(\d+)\s*(months?|mnths?|mths?|mts?|weeks?|wks?|days?|dys?)\b", low)
    if d:
        n, unit = int(d.group(1)), (d.group(2) or "")
        if n:
            r["days"] = _days(n, unit)
            if not unit:
                r["notes"].append("no unit after the duration: read as days")
    if r["days"] is None and fields.get("duration"):  # e.g. a bracket "} x 1 month" the reader saw (set 2 cards)
        fd = re.search(rf"(\d+)\s*{DURATION}?", str(fields["duration"]).lower())
        if fd and int(fd.group(1)):
            r["days"] = _days(int(fd.group(1)), fd.group(2) or "")
    if r["kind"] == "home" and r["days"] is None and not r.get("every_days"):
        flags.append("no duration written: the ANM/MO sets it at review")
    food_text = low + " " + str(fields.get("food") or "") + " " + str(fields.get("timing") or "").lower()
    if re.search(r"\bwith\s+(food|meals?)\b|खाने\s*के\s*साथ|भोजन\s*के\s*साथ", low) or fields.get("food") == "with":
        # "with food" (user, 2026-12-28: a fifth option; the reminder wording needs Dr. Garima's sign-off). The
        # written text wins over the reader's field, which only knows before / after.
        r["food"] = "with"
        return r
    if re.search(r"\baft\.?\s*(food|meals?)\b|\ba/f\b", low):
        food_text += " after food"
    if re.search(
        r"\b(ac|pc|bbf|bf|before food|after food|before meals?|after meals?|empty stomach)\b|खाने (से पहले|के बाद)|"
        r"\bbefore\b|\bafter\b|before_breakfast",
        food_text,
    ):
        r["food"] = (
            "before_breakfast"
            if re.search(r"\bbbf\b|before_breakfast", food_text)
            else "before"
            if re.search(r"\bac\b|\bbf\b|before|empty|खाने से पहले", food_text)
            else "after"
        )
    return r


EARLY = re.compile(r"as early as|\bas early\b|asap|at the earliest|जल्द से जल्द|जल्दी")


def follow_up(text: str) -> int | None:
    """A visit reminder from a follow-up note: days after the prescription, or None (the ANM/MO sets the date).
    "As early as possible" = 1: reminders from the next day (Dr. Garima, 2026-12-22)."""
    low = text.lower()
    if re.search(r"\bif\b", low):
        return None  # conditional ("if symptoms don't improve"): no fixed date
    if EARLY.search(low):
        return 1
    m = re.search(r"(\d+)\s*(months?|mnths?\b|mths?\b|mts?\b|mo\b|weeks?|wks?|days?|d\b)", low)
    if not m and re.search(r"\b(a|one)\s+month\b", low):
        return 30
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * 30 if unit.startswith("m") else n * 7 if unit.startswith("w") else n


def norm_slots(s: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (s or {}).items() if v}


def compare(ai: dict[str, Any], rl: dict[str, Any]) -> list[str]:
    diffs = []
    if ai.get("kind") != rl["kind"]:
        diffs.append(f"kind: AI {ai.get('kind')}, rules {rl['kind']}")
    if rl["kind"] == "home" and ai.get("kind") == "home":
        if norm_slots(ai.get("slots")) != norm_slots(rl["slots"]):
            diffs.append(f"times of day: AI {norm_slots(ai.get('slots'))}, rules {norm_slots(rl['slots'])}")
        if ai.get("days") != rl["days"]:
            diffs.append(f"days: AI {ai.get('days')}, rules {rl['days']}")
    if rl["kind"] == "as_needed" and ai.get("max_per_day") != rl["max_per_day"]:
        diffs.append(f"max per day: AI {ai.get('max_per_day')}, rules {rl['max_per_day']}")
    if (ai.get("food") or None) != rl["food"]:
        diffs.append(f"food: AI {ai.get('food')}, rules {rl['food']}")
    return diffs
