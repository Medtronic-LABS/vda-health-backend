"""Reading a MASKED prescription photo with Gemini, then checking the lines.

Only the privacy gateway's masked copy is ever passed in here (app/rx/service.py enforces it).
  read()        photo -> lines exactly as written (prompt tested on 50 cards; copied from tools/rx_extract.py)
  interpret()   the lines -> the AI's own schedule, compared with the fixed rules (rules.py)
  suggest()     short forms / brands -> a suggested full name for the ANM/MO (never applied automatically)
"""

import base64
import json
import logging
import re
import time
from typing import Any, cast

import httpx

from . import settings as cfg
from .rules import INTERPRET_PROMPT

log = logging.getLogger("rx")


class LLMError(Exception):
    """The AI call failed (moved here from the removed document-search code, 2026-12-24)."""


def parse_json(text: str) -> dict[str, Any]:
    """The JSON object in a model reply (tolerates ```json fences and text around it)."""
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    return cast(dict[str, Any], json.loads(cleaned[start : end + 1]))


READ_PROMPT_V2 = """You read a photo of a doctor's prescription (an Indian outpatient prescription, handwritten in English, sometimes
with Hindi or Bengali words or digits). Extract the text EXACTLY as written. Do not correct, complete or "improve"
anything from medical knowledge. If a part cannot be read with confidence, give your best reading and list that field
in "unclear".

Rules:
- One entry per medicine line in the prescription / advice list (Rx, Adv, Advice).
- Lines that say the patient is ALREADY taking a medicine ("on T. Amlo 5mg", "Patient already on ...") get status
  "already_on". Crossed-out text is not part of the prescription; a whole crossed-out line gets status "crossed_out".
- A bracket, brace or vertical line next to several medicine lines with one duration written once beside it
  ("} 1 month", "} x 3 days", "| x 1 mth") applies that duration to EVERY line it covers: give the duration on each of
  those lines, not only the line it is written next to. The duration (or a timing / food note) is often written
  sideways or rotated beside a tall bracket: read it too. Give the lines one bracket covers the same "group" letter
  ("A", then "B" for a second bracket); lines not in a bracket get group null.
- What is written on the line BELOW a medicine name (dose amount, pattern, timing, duration) belongs to that medicine.
- A medicine given first at one dose and then at another ("Inj X 200 mg stat, then 100 mg OD x 4 days", "Day 1 ...
  followed by ... Day 2-5") is TWO entries with the same name, each with its own strength, frequency and duration.
- Keep these apart:
  strength  = strength of the product as written: "40 mg", "500mg", "0.125 mg", "5ml/100mg" (null if not written)
  amount    = how much per dose as written: "4 ml", "1 tsp", "1/2 tab", "1 tab", "2 puffs", "1 drop", "0.4 ml"
  duration  = ONLY a length of time written, with the unit as a word: "5 days", "1 month", "2 weeks" (for "x 5d",
              "1 mth", "2 wks", "2/52"), or "Day 2 - Day 5" as written
  quantity  = how much to dispense: "#10", "10 tabs", "1 bottle", "1 strip", or a circled number WITHOUT "x" beside
              the medicine ("— (30)")
  "x" followed by a number is a duration in days: "x 30", "x (30)", "} x 30" = "30 days". A pack or tablet count is
  never a duration.
  Puffs, drops, units of insulin and "tab"/"tsp" counts always go in amount, never in strength ("MDI Foracort 2 puffs
  BD" -> strength null, amount "2 puffs"). For IV fluids, the volume to give ("500 ml") is the amount and the
  concentration ("0.9%", "5%") is the strength.
- frequency = as written (OD, BD, TDS, QID, HS, SOS, "twice daily", "4 hrly", "stat", "2 बार").
  pattern = the doses for morning-afternoon-night as numbers, worked out from what is written:
    "1-0-1", "1 — 1" or "1 ____ 1" (two marks joined by a line) = "1-0-1"; "1—1—1", three ticks "|——|——|" = "1-1-1";
    "0—0—1", "o—x" style: 0, o, x or a dash in a slot = none; "½" = half; OD = "1-0-0" (or "0-0-1" if HS/night);
    BD = "1-0-1"; TDS / TID = "1-1-1"; HS = "0-0-1"; SOS / PRN / stat = null.
    Hindi/Bengali digits: १ २ ३ / ১ ২ ৩ = 1 2 3; "बार" = times, "रात" = night, "सुबह" = morning, "दिन" = days.
    If it cannot be worked out, null.
- timing: "HS" if bedtime; "BBF" if before breakfast. food: "before" (AC, before food/meals, BBF, khali pet) or
  "after" (PC, after food/meals) only if written, else null.
- form: tablet | capsule | syrup | drops | inhaler | gel | cream | injection | nebulisation | iv_fluid | other.
- as_needed is true for SOS / PRN / when needed.
- Tests, follow-up, advice (diet, exercise) and referrals are NOT medicines: put them in "other".
- Ignore printed form text, vital signs and the signature. Black or white boxes hide personal details on purpose.

Examples (written -> entry):
"Syp Crocin DS 4 ml  SOS (4 hrly)" -> {"name": "Crocin DS", "form": "syrup", "strength": null, "amount": "4 ml",
  "frequency": "SOS (4 hrly)", "pattern": null, "duration": null, "quantity": null, "as_needed": true}
"T. Pan 40mg   1 —— 0 —— 0   x 7 days" -> {"name": "Pan", "form": "tablet", "strength": "40mg", "amount": null,
  "frequency": null, "pattern": "1-0-0", "duration": "7 days", "quantity": null, "as_needed": false}
"T. Amlo 10mg ODHS x (30)" -> {"name": "Amlo", "form": "tablet", "strength": "10mg", "amount": null,
  "frequency": "OD", "pattern": "0-0-1", "timing": "HS", "duration": "30 days", "quantity": null, "as_needed": false}
"Cap Neurokind plus — (30)" with "0 ——— 1" on the next line -> {"name": "Neurokind plus", "form": "capsule",
  "strength": null, "amount": null, "frequency": null, "pattern": "0-0-1", "duration": null, "quantity": "30",
  "as_needed": false}
"T. Rantac 1 tab OD BBF" -> {"name": "Rantac", "form": "tablet", "strength": null, "amount": "1 tab",
  "frequency": "OD", "pattern": "1-0-0", "timing": "BBF", "food": "before", "duration": null, "quantity": null,
  "as_needed": false}

Return JSON only:
{"date_on_card": "as written or null",
 "diagnosis": "short, as written",
 "medicines": [{"written": "the whole line as written", "name": "medicine name exactly as written (Amlo stays Amlo)",
   "form": "...", "strength": "... or null", "amount": "... or null", "frequency": "... or null",
   "pattern": "... or null", "timing": "HS | BBF | null", "food": "before | after | null",
   "duration": "... or null", "quantity": "... or null", "as_needed": false, "group": "A | B | null",
   "status": "new | already_on | crossed_out", "unclear": ["field names that are hard to read"]}],
 "other": [{"type": "test | follow_up | advice | referral", "text": "..."}]}"""

# The CHECK reading also says where each line is written (box_2d), used only to place the reading beside the line on
# the review screen. Not asked in the MAIN reading (2026-12-22): with the box request in the main prompt, AIIMS set 1
# names went from 64/64 to 63/64 in two runs (one-letter slips: Bevon -> Becon, Salbutamol -> Salbutomol).
BOX_REQUEST = """
Also give, for every medicine and every "other" item, "box_2d": [ymin, xmin, ymax, xmax] = where that line is written
on the photo, normalised 0-1000 (y from the top, x from the left), covering the whole written line including its dose
and duration (used only to show the reading next to the line)."""

# Hindi instructions (2026-12-23, Dr. Garima: pilot prescriptions will have "some Hindi text, especially instructions
# for medication"). Inserted before the examples of prompt v2 when RX_READ_HINDI is on.
HINDI_RULES = """- Instructions are often written in Hindi (Devanagari) beside or below a medicine, sometimes mixed with English.
  Read them and use their meaning in the fields; keep the Hindi words in "written". Examples:
    "4 बार" / "दिन में 4 बार" = 4 times a day: frequency "4 times a day", pattern null;
    "3 बार" / "दिन में तीन बार" = frequency "TDS", pattern "1-1-1";  "2 बार" / "दो बार" / "सुबह-शाम" = "BD", "1-0-1";
    "1 बार" / "एक बार" / "रोज़" = "OD";  "रात को" / "सोते समय" = pattern "0-0-1", timing "HS";
    "सुबह" = morning; "दोपहर" = afternoon; "शाम" = evening (night slot);
    "खाने के बाद" = food "after"; "खाने से पहले" / "खाली पेट" = food "before";
    "5 दिन" = duration "5 days"; "1 हफ्ता" = "1 week"; "1 महीना" = "1 month";
    "बुखार में" / "बुखार होने पर" / "ज़रूरत पड़ने पर" / "दर्द होने पर" = as_needed true (write the reason in frequency).
  A Hindi number of times always wins over a guess from the dose pattern.
"""

# The reader's prompt: v2 (2026-12-22: amount / quantity kept apart, dose notations, examples) with the Hindi
# instruction rules (2026-12-23). The December v1 prompt and the switches were dropped when moving into this backend.
READ_PROMPT = READ_PROMPT_V2.replace(
    "\nExamples (written -> entry):", "\n" + HINDI_RULES + "\nExamples (written -> entry):"
)
CHECK_PROMPT = READ_PROMPT + BOX_REQUEST

SUGGEST_PROMPT = """Below are medicine lines from an Indian OPD prescription, exactly as written by the doctor.
For each line, if the medicine name is a short form, a brand name or misspelt (e.g. "Amlo", "PCM", "Bevon",
"Amlodipin"), give the usual full name of the medicine it most likely means; if the name is already a full
generic name, or you are not sure, give null. Do not change strengths or anything else.

Lines:
{lines}

Return JSON only: {"lines": [{"n": 1, "suggested_name": "Amlodipine" or null}, ...]}"""


def _gemini(model: str, parts: list[dict[str, Any]], timeout: float, thinking: str = "") -> dict[str, Any]:
    key = cfg.gemini_key()
    if not key:
        raise LLMError("No LLM configured")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }
    if thinking:  # e.g. "minimal": no thinking on Flash (Pro cannot turn it off)
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
    for attempt in range(4):
        try:
            r = httpx.post(url, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
        except httpx.HTTPError as exc:
            if attempt < 3:
                time.sleep(10)
                continue
            raise LLMError(f"Gemini request failed: {type(exc).__name__}") from exc
        if r.status_code in (429, 500, 503, 504) and attempt < 3:
            log.warning("Gemini (%s) returned %s, retrying", model, r.status_code)
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise LLMError(f"Gemini returned {r.status_code}")
        try:
            out = r.json()
            text = "".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"] if not p.get("thought"))
            data = _json(text)
        except (KeyError, IndexError, ValueError) as exc:
            if attempt < 3:
                continue
            raise LLMError("Unexpected Gemini response") from exc
        data["_usage"] = out.get("usageMetadata", {})
        return data
    raise LLMError("Gemini: no answer")


def _json(text: str) -> dict[str, Any]:
    """The model's JSON. Some models answer with a bare list instead of {"lines": [...]}; accept both."""
    t = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(t)
    except ValueError:
        data = parse_json(t)
    if isinstance(data, list):
        data = {"lines": data}
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _read_once(parts: list[dict[str, Any]], model: str, thinking: str, timeout: float) -> dict[str, Any]:
    data = _gemini(model, parts, timeout, thinking)
    if "medicines" not in data and "lines" in data:  # a bare list came back: it is the medicine list
        data["medicines"] = data.pop("lines")
    return data


def read(masked_jpeg: bytes) -> dict[str, Any]:
    """Two readings at the same time (2026-12-21): the main one (3.6 Flash, high thinking) and a check reading
    (3.6 Flash, no thinking). Each medicine of the main reading gets "check" (does the check reading have the same
    name and fields?), "catalogue" (is the name in the official medicine lists?) and "score" (confidence()).
    A Pro third reading on Low medicines was tried on 2026-12-22 and removed (user): red 26% -> 17% on other clinics
    for about Rs 13 per prescription it ran on.
    Line positions (box_2d) come from the CHECK reading (CHECK_PROMPT) and are copied onto the main reading's medicines
    and "other" items in annotate(); asking for them in the main reading cost one name per run on AIIMS set 1. If the
    check reading fails there are no positions and the review screen shows the plain list."""
    from concurrent.futures import ThreadPoolExecutor

    image = {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(masked_jpeg).decode()}}
    parts: list[dict[str, Any]] = [image, {"text": READ_PROMPT}]
    check_parts: list[dict[str, Any]] = [image, {"text": CHECK_PROMPT}]
    t = time.time()
    with ThreadPoolExecutor(2) as ex:
        main_f = ex.submit(_read_once, parts, cfg.read_model(), cfg.read_thinking(), 180)
        check_f = ex.submit(_read_once, check_parts, cfg.read_model(), cfg.check_thinking(), 120)
        try:
            data, model, thinking = main_f.result(), cfg.read_model(), cfg.read_thinking()
        except LLMError:
            log.warning("reading with %s failed; trying %s", cfg.read_model(), cfg.fallback_model())
            data, model, thinking = _read_once(parts, cfg.fallback_model(), "", 420), cfg.fallback_model(), "default"
        try:
            check = check_f.result()
        except LLMError:
            check = None
    usage = data.pop("_usage", {})
    if check is not None:
        check.pop("_usage", None)
    annotate(data, check)
    fill_group_durations(data)
    data["_meta"] = {
        "model": model,
        "thinking": thinking,
        "check": None if check is None else cfg.check_thinking(),
        "seconds": round(time.time() - t, 1),
        "usage": usage,
    }
    return data


def _same_name(a: str, b: str) -> bool:
    from .catalogue import key

    a, b = key(a or ""), key(b or "")
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    import difflib

    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88  # about one letter in a name of 8+


def _same(a: Any, b: Any) -> bool:
    def n(v: Any) -> str:
        return re.sub(r"\W", "", str(v or "").lower())

    return n(a) == n(b)


def _box(v: Any) -> list[float] | None:
    """A usable box_2d [ymin, xmin, ymax, xmax] in 0-1000, else None."""
    try:
        y0, x0, y1, x1 = (float(n) for n in v)
    except (TypeError, ValueError):
        return None
    return [y0, x0, y1, x1] if 0 <= y0 < y1 <= 1000 and 0 <= x0 < x1 <= 1000 else None


def _copy_boxes(data: dict[str, Any], check: dict[str, Any] | None) -> None:
    """Line positions from the check reading onto the main reading (see read()). A medicine takes the box of its check
    twin (same name); without a twin, the check medicine at the same place in the list, but only when both readings
    found the same number of medicines. An "other" item takes the box of the check item with the most similar text
    (same type preferred), else the one at the same place when the counts match. Anything else gets no box."""
    import difflib

    if check is None:
        return
    meds, cmeds = data.get("medicines") or [], check.get("medicines") or []
    for i, m in enumerate(meds):
        if _box(m.get("box_2d")):
            continue
        twin = next((o for o in cmeds if o.get("name") and _same_name(m.get("name"), o.get("name"))), None)
        if twin is None and len(cmeds) == len(meds):
            twin = cmeds[i]
        m["box_2d"] = _box((twin or {}).get("box_2d"))
    oth, coth = data.get("other") or [], check.get("other") or []
    for i, o in enumerate(oth):
        if _box(o.get("box_2d")):
            continue
        best, best_r = None, 0.0
        for c in coth:
            r = difflib.SequenceMatcher(
                None, str(o.get("text") or "").lower(), str(c.get("text") or "").lower()
            ).ratio()
            r += 0.1 if c.get("type") == o.get("type") else 0
            if r > best_r:
                best, best_r = c, r
        if best_r < 0.6:
            best = coth[i] if len(coth) == len(oth) else None
        o["box_2d"] = _box((best or {}).get("box_2d"))


def fill_group_durations(data: dict[str, Any]) -> dict[str, Any]:
    """Backup for a duration written once beside a bracket (2026-12-30, set 2): the reader marks the lines one bracket
    covers with the same "group" letter. Lines of a group without a duration take the group's duration, but only if
    the group has exactly one duration, its lines follow each other in the list and, when every line has a box, in
    the photo (no line of another group or outside the group sits between them). Never across groups. The line gets
    "duration_from": "bracket"; nothing else is flagged."""
    meds = data.get("medicines") or []
    groups: dict[str, list[int]] = {}
    for i, m in enumerate(meds):
        g = str(m.get("group") or "").strip().upper()
        if g and g not in ("NULL", "NONE"):
            groups.setdefault(g, []).append(i)
    for idx in groups.values():
        if len(idx) < 2 or idx != list(range(idx[0], idx[-1] + 1)):
            continue
        durations = {str(meds[i].get("duration")).strip() for i in idx if meds[i].get("duration")}
        if len(durations) != 1:
            continue
        boxes = [_box(m.get("box_2d")) for m in meds]
        if all(boxes):
            ys = sorted(range(len(meds)), key=lambda i: (boxes[i] or [0])[0])
            pos = sorted(ys.index(i) for i in idx)
            if pos != list(range(pos[0], pos[-1] + 1)):
                continue
        (duration,) = durations
        for i in idx:
            if not meds[i].get("duration"):
                meds[i]["duration"] = duration
                meds[i]["duration_from"] = "bracket"
    return data


def annotate(data: dict[str, Any], check: dict[str, Any] | None) -> dict[str, Any]:
    """Per medicine: check agreement, medicine-list match and the confidence score; line positions from the check
    reading (_copy_boxes)."""
    from . import catalogue

    _copy_boxes(data, check)
    others = [m for m in ((check or {}).get("medicines") or []) if m.get("name")]
    for m in data.get("medicines") or []:
        c = catalogue.match(m.get("name") or "")
        m["catalogue"] = {"found": c["found"], "best": c["best"], "score": c["score"]}
        twin = next((o for o in others if _same_name(m.get("name"), o.get("name"))), None)
        if check is None:
            m["check"] = None
        else:
            m["check"] = {
                "name": twin is not None,
                **{
                    f: (twin is not None and _same(m.get(f), twin.get(f)))
                    for f in ("strength", "pattern", "frequency", "duration", "food")
                },
            }
        m["score"] = confidence(m)
    return data


SECOND_LOOK_PROMPT = """Look again at this prescription photo. For each line below you read the medicine name shown,
but that name is not in the list of medicines sold in India. The closest names in the list are given. Look at the
handwriting of that line again and give the name EXACTLY as the doctor wrote it: one of the list names if the
handwriting fits it, else your own reading (corrected if you now read it differently). Never pick a list name only
because it is similar: the letters on the photo decide.

Lines:
{lines}

Return JSON only: {"lines": [{"n": 1, "name": "...", "fits_list_name": true or false}]}"""


def second_look(jpeg: bytes, data: dict[str, Any]) -> dict[str, Any]:
    """Names not found in the medicine list get a second look with the closest list names (2026-12-21).
    Adds per medicine: "catalogue" (found / best / score) and, when the name changed, "first_reading"."""
    from . import catalogue

    meds = data.get("medicines") or []
    ask = []
    for i, m in enumerate(meds):
        c = catalogue.match(m.get("name") or "")
        m["catalogue"] = {"found": c["found"], "best": c["best"], "score": c["score"]}
        if not c["found"] and c["candidates"] and (m.get("status") or "new") != "crossed_out":
            ask.append((i, m.get("name"), c["candidates"]))
    if not ask:
        return data
    lines = "\n".join(
        f'{n}. you read "{name}"; closest list names: {", ".join(cands)}' for n, (_i, name, cands) in enumerate(ask, 1)
    )
    parts: list[dict[str, Any]] = [
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}},
        {"text": SECOND_LOOK_PROMPT.replace("{lines}", lines)},
    ]
    try:
        out = _gemini(cfg.read_model(), parts, 60, cfg.read_thinking()).get("lines", [])
    except LLMError:
        return data
    for n, (i, name, _c) in enumerate(ask, 1):
        new = next((x.get("name") for x in out if x.get("n") == n and x.get("name")), None)
        m = meds[i]
        m["second_look"] = True
        if new and new.strip() != (name or "").strip():
            m["first_reading"], m["name"] = name, new.strip()
            c = catalogue.match(new)
            m["catalogue"] = {"found": c["found"], "best": c["best"], "score": c["score"]}
    return data


def confidence(m: dict[str, Any]) -> int:
    """Confidence that the medicine NAME is right, 0-100. Each value is the share of names read correctly in that group
    (rounded down), measured on stored readings with the official medicine lists (2026-12-22): 46 modern Indian Kaggle
    prescriptions (161 medicines, answer key by AI) and AIIMS set 1 (64 medicines, checked by Dr. Garima):
      both readings agree, name in the official lists              95   other clinics 100% (17%)  AIIMS 98% (89%)
      both agree, name not in the lists (brand, local name)        91   other clinics 95% (57%)   AIIMS 100% (11%)
      readings differ / name unclear                               60   other clinics 60% (26%)   AIIMS none
    No check reading (it failed): 75."""
    if m.get("check") is None:
        return 75
    if not m["check"].get("name") or "name" in (m.get("unclear") or []):
        return 60
    return 95 if (m.get("catalogue") or {}).get("found") else 91


def _numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}. {w}" for i, w in enumerate(lines, 1))


def interpret(lines: list[str]) -> list[dict[str, Any]]:
    if not lines:
        return []
    text = INTERPRET_PROMPT.replace("{lines}", _numbered(lines)).replace("{{", "{").replace("}}", "}")
    return cast(list[dict[str, Any]], _gemini(cfg.check_model(), [{"text": text}], 120).get("lines", []))


def suggest(lines: list[str]) -> list[dict[str, Any]]:
    if not lines:
        return []
    prompt = SUGGEST_PROMPT.replace("{lines}", _numbered(lines))
    return cast(list[dict[str, Any]], _gemini(cfg.check_model(), [{"text": prompt}], 120).get("lines", []))
