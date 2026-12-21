"""Fixed reminder rules for prescription lines, approved by Dr. Garima (2026-12-14 and 2026-12-16).

Copied unchanged from docs/analysis/prescription-test/scripts/interpret.py, where they were tested on 50 cards.
Keep the two in step: a rule change is made there first, checked on both sets, then copied here.
"""
import re

INTERPRET_PROMPT = """You interpret medicine lines from one Indian OPD prescription (already transcribed, written by a doctor).
Turn EACH line into a fixed format for medicine reminders. Interpret only what is written: never add a medicine,
dose, time or duration that is not written, and never use medical knowledge to "correct" anything.

Rules:
- Text in [struck: ...] is crossed out: ignore it. [struck?: ...] means it may be crossed out: list it in "unclear".
- "BD f/b SOS" (f/b = followed by): the medicine is taken regularly (BD) first and then only when needed: kind
  "home" with the BD slots, and "then only when needed" in "unclear" only if the period is not written.
- kind: "history" for medicines the patient is ALREADY taking (e.g. "on T. Amlo", "On medication", "Patient already
  on"); "clinic" for treatment given at the clinic/hospital (nebulisation, IV fluid, infusion, "every 20 mins");
  "as_needed" for SOS / PRN / when needed; otherwise "home".
- slots: tablets (or ml, puffs) per time of day. OD = once a day: {"any": 1}, unless HS (bedtime) is written, then
  {"night": 1} with bedtime true. BD = {"morning": 1, "night": 1}. TDS = {"morning": 1, "afternoon": 1, "night": 1}.
  A pattern like 1-0-1 or 2-1-2 gives morning-afternoon-night amounts and wins over the code. A pattern AGREES with
  the code when the number of non-zero times matches (BD with 1-0-1, OD with 0-1-0, TDS with 1-1-1 are consistent).
  Amounts are in dose_unit units: "5ml" -> 5 (ml), "2 puffs" -> 2 (puff); otherwise 1 tablet unless a pattern says
  more. For history, clinic and as_needed lines, slots is {}.
- dose_unit: tablet, ml, puff, application (gel), drop, or other.
- days: duration in days. "x 30" or "x30d" = 30; 1 month = 30; 1 week = 7. A bracket "}" with a duration applies to
  the lines it covers. If no duration is written, null (never guess).
- max_per_day: for as-needed lines with a limit (e.g. "max 3/day"), else null.
- food: "before" or "after" only if written (AC, PC, BF, before/after food, empty stomach), else null. BBF = before
  breakfast: food "before_breakfast", and with OD the slots are {"morning": 1}.
- unclear: list what is contradictory or cannot be interpreted with confidence, in a few words each.

Lines:
{lines}

Return JSON only: {{"lines": [{{"n": 1, "kind": "...", "slots": {{}}, "bedtime": false, "dose_unit": "...",
"days": null, "max_per_day": null, "food": null, "unclear": []}}, ...]}}"""

# ---------------------------------------------------------------- fixed code rules
def rules(written, form):
    t = re.sub(r"\[struck: [^\]]*\]", " ", written)
    if "[struck:" in written and not re.search(r"[a-z]{3,}", re.sub(r"\(\d+\)|\d+\)", " ", t), re.I):
        return {"kind": "crossed_out", "shown": False, "slots": {}, "bedtime": False, "dose_unit": None, "days": None,
                "max_per_day": None, "food": None, "flags": [], "notes": []}
        # the whole line is crossed out: no reminder and not shown after extraction (Dr. Garima, 2026-12-16)
    flags = []
    if "[struck?" in t:
        flags.append("a part may be crossed out")
        t = re.sub(r"\[struck\?: ([^\]]*)\]", r"\1", t)
    if "[name unclear]" in t:
        flags.append("medicine name not readable: the ANM/MO confirms it")
    low = t.lower()
    r = {"kind": "home", "slots": {}, "bedtime": False, "dose_unit": None, "days": None, "max_per_day": None,
         "food": None, "flags": flags, "notes": []}
    if re.match(r"\s*\(?\s*(on t\.|on medication|patient already on|patient is on)", low):
        r["kind"] = "history"
        return r
    if form in ("nebulisation", "iv_fluid", "injection_infusion") or re.search(r"every \d+ min|iu/kg/hr|nacl|neb\.", low):
        r["kind"] = "clinic"
        return r
    r["dose_unit"] = {"syrup": "ml", "inhaler": "puff", "gel": "application"}.get(form, "tablet")
    if re.search(r"\batt\b|hrze", low):    # TB course (Dr. Garima, 2026-12-16): the ANM/MO sets the reminders
        r["kind"] = "anm_sets"
        flags.append("TB treatment course: the ANM/MO sets the reminders")
        return r
    if (form == "inhaler" or re.search(r"\b(mdi|inhaler|rotacap)", low)) and re.search(r"\d\s*mg\b", low):
        flags.append("unit written as mg for an inhaler (usually mcg): the ANM/MO confirms")   # Dr. Garima, 2026-12-16
    sos = bool(re.search(r"\b(sos|prn)\b", low))
    followed_by = bool(re.search(r"\bf/b\b|followed by", low))
    code = None
    for c, n in (("qid", 4), ("tds", 3), ("tid", 3), ("bd", 2), ("bid", 2)):
        if re.search(rf"\b{c}\b", low):
            code = n
            break
    if code is None and re.search(r"\bod|odhs|hsod|\bhs\b", low):
        code = 1                          # "HS" alone = once a day at bedtime (set 2)
    r["bedtime"] = bool(re.search(r"hs", low.replace("hsp", "")) and re.search(r"\bhs|odhs|hsod|od hs", low))
    m = re.search(r"(?<![\w.])([\dx])\s*-\s*([\dx])\s*-\s*([\dx])(?![\w.])", t.lower())   # x-x-1: x = none
    puffs = re.search(r"(\d+)\s*puffs?", low)
    tsp = re.search(r"(\d+(?:\.\d+)?)\s*tsp", low)
    if tsp:
        r["dose_unit"] = "tsp"
    ml = re.search(r"(\d+(?:\.\d+)?)\s*ml", low)
    amount = (int(puffs.group(1)) if puffs else float(tsp.group(1)) if tsp else
              float(ml.group(1)) if ml else 1)
    if amount == int(amount):
        amount = int(amount)
    if sos and followed_by and code:
        sos = False                       # "BD f/b SOS": regular reminders first, then only when needed
        r["notes"].append("then only when needed (SOS)")
    if sos:
        r["kind"] = "as_needed"
        mx = re.search(r"max\s*(\d+)", low)
        r["max_per_day"] = int(mx.group(1)) if mx else None
        if code:
            flags.append("both a regular frequency and SOS")
    elif m:
        a = [0 if x == "x" else int(x) for x in m.groups()]
        r["slots"] = {k: v for k, v in zip(("morning", "afternoon", "night"), a) if v}
        if code and code != sum(1 for v in a if v):
            flags.append(f"code says {code} times a day, pattern {m.group(0)} says {sum(1 for v in a if v)}")
    elif code == 1:
        bbf = bool(re.search(r"\bbbf\b", low))          # BBF = before breakfast (Dr. Garima, 2026-12-16)
        r["slots"] = {"night": amount} if r["bedtime"] else {"morning": amount} if bbf else {"any": amount}
    elif code == 2:
        r["slots"] = {"morning": amount, "night": amount}
        if re.search(r"\bbbf\b", low):
            flags.append("BBF (before breakfast) with BD: the ANM/MO confirms which dose is before breakfast")
    elif code == 3:
        r["slots"] = {"morning": amount, "afternoon": amount, "night": amount}
    elif code == 4:
        flags.append("four times a day: slots need a decision")
    else:
        flags.append("no frequency written")
    d = (re.search(r"(?:\bx|\}|\s-)\s*(\d+)\s*(months?|mo\b|mts?\b|m\b|weeks?|wks?\b|w\b|days?|dys?\b|d\b)?",
                   low) or re.search(r"\b(\d+)\s*(months?|weeks?|days?)\b", low))
    if not d and re.search(r"\b(a|one)\s+month\b", low):
        d = re.match(r"(1)(month)", "1month")
    if d:
        n, unit = int(d.group(1)), (d.group(2) or "")
        r["days"] = n * 30 if unit.startswith("m") else n * 7 if unit.startswith("w") else n
        if not unit:
            r["notes"].append("no unit after the duration: read as days")
    if r["kind"] == "home" and r["days"] is None:
        flags.append("no duration written: the ANM/MO sets it at review")
    if re.search(r"\b(ac|pc|bbf|bf|before food|after food|before meals?|after meals?|empty stomach)\b", low):
        r["food"] = ("before_breakfast" if re.search(r"\bbbf\b", low) else
                     "before" if re.search(r"\bac\b|\bbf\b|before|empty", low) else "after")
    return r


def follow_up(text):
    """A visit reminder from a follow-up note: days after the prescription, or None (the ANM/MO sets the date)."""
    low = text.lower()
    if re.search(r"\bif\b", low):
        return None                       # conditional ("if symptoms don't improve"): no fixed date
    m = re.search(r"(\d+)\s*(months?|mo\b|weeks?|wks?|days?|d\b)", low)
    if not m and re.search(r"\b(a|one)\s+month\b", low):
        return 30
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * 30 if unit.startswith("mo") else n * 7 if unit.startswith("w") else n


def norm_slots(s):
    return {k: v for k, v in (s or {}).items() if v}


def compare(ai, rl):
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


