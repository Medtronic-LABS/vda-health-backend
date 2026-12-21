"""Reading a MASKED prescription photo with Gemini, then checking the lines.

Only the privacy gateway's masked copy is ever passed in here (app/rx/service.py enforces it).
  read()        photo -> lines exactly as written (prompt tested on 50 cards; copied from tools/rx_extract.py)
  interpret()   the lines -> the AI's own schedule, compared with the fixed rules (rules.py)
  suggest()     short forms / brands -> a suggested full name for the ANM/MO (never applied automatically)
"""
import base64
import json
import time

import httpx

from .. import config
from ..rag.llm import LLMError, parse_json
from ..util import log
from .rules import INTERPRET_PROMPT

READ_PROMPT = """You read a photo of a doctor's OPD card (an Indian outpatient prescription, handwritten in English).
Extract the text EXACTLY as written. Do not correct, complete or "improve" anything: no changing a medicine name,
strength, dose, frequency or duration based on medical knowledge. If a part cannot be read with confidence, give
your best reading and list that field in "unclear".

Rules:
- One entry per medicine line in the prescription / advice list (Rx, Adv, Advice).
- Lines that say the patient is ALREADY taking a medicine (e.g. "on T. Amlo 5mg", "Patient already on ...",
  "On medication ...") are separate entries with status "already_on".
- Crossed-out (struck-through) text is NOT part of the prescription: put it in "written" as [struck: ...] and
  read only what is not crossed out. A whole line that is crossed out gets status "crossed_out".
- A bracket or brace next to several lines with one duration (e.g. "} 1 month") applies that duration to every
  line it covers. Look along the right edge too: the duration may be written sideways (vertically) beside a tall
  bracket.
- Keep abbreviations as written in "frequency" (OD, BD, TDS, HS, SOS, ODHS ...); "pattern" is a dose pattern like
  1-0-1 if written. "timing" is "HS" when HS (bedtime) is written.
- form: tablet | capsule | syrup | inhaler | gel | drops | injection | nebulisation | iv_fluid | injection_infusion.
- as_needed is true for SOS / when needed.
- Tests, follow-up, advice (diet, exercise, smoking) and referrals are NOT medicines: put them in "other".
- Ignore the printed form text, vital signs in the margin and the doctor's signature.
- Black boxes hide personal details on purpose; ignore them.

Return JSON only:
{"date_on_card": "as written or null",
 "diagnosis": "short, as written",
 "medicines": [{"written": "...", "name": "medicine name exactly as written, never expand abbreviations (Amlo stays Amlo)",
   "form": "...", "strength": "... or null", "pattern": "... or null", "frequency": "... or null",
   "timing": "HS or null", "duration": "... or null", "as_needed": false,
   "status": "new | already_on | crossed_out", "unclear": ["field names that are hard to read"]}],
 "other": [{"type": "test | follow_up | advice | referral", "text": "..."}]}"""

SUGGEST_PROMPT = """Below are medicine lines from an Indian OPD prescription, exactly as written by the doctor.
For each line, if the medicine name is a short form, a brand name or misspelt (e.g. "Amlo", "PCM", "Bevon",
"Amlodipin"), give the usual full name of the medicine it most likely means; if the name is already a full
generic name, or you are not sure, give null. Do not change strengths or anything else.

Lines:
{lines}

Return JSON only: {"lines": [{"n": 1, "suggested_name": "Amlodipine" or null}, ...]}"""


def _gemini(model: str, parts: list, timeout: float, thinking: str = "") -> dict:
    if not config.GEMINI_API_KEY:
        raise LLMError("No LLM configured")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    if thinking:                                    # e.g. "minimal": no thinking on Flash (Pro cannot turn it off)
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
    for attempt in range(4):
        try:
            r = httpx.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body, timeout=timeout)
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


def _json(text: str) -> dict:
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


def read(masked_jpeg: bytes) -> dict:
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(masked_jpeg).decode()}},
             {"text": READ_PROMPT}]
    t = time.time()
    try:
        data = _gemini(config.RX_READ_MODEL, parts, 120, config.RX_READ_THINKING)
        model = config.RX_READ_MODEL
        if "medicines" not in data and "lines" in data:      # a bare list came back: it is the medicine list
            data["medicines"] = data.pop("lines")
    except LLMError:
        log.warning("reading with %s failed; trying %s", config.RX_READ_MODEL, config.RX_FALLBACK_MODEL)
        data = _gemini(config.RX_FALLBACK_MODEL, parts, 420)          # Pro: can take minutes
        model = config.RX_FALLBACK_MODEL
        if "medicines" not in data and "lines" in data:
            data["medicines"] = data.pop("lines")
    data["_meta"] = {"model": model, "thinking": config.RX_READ_THINKING if model == config.RX_READ_MODEL else "default",
                     "seconds": round(time.time() - t, 1), "usage": data.pop("_usage", {})}
    return data


def _numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}. {w}" for i, w in enumerate(lines, 1))


def interpret(lines: list[str]) -> list[dict]:
    if not lines:
        return []
    text = INTERPRET_PROMPT.replace("{lines}", _numbered(lines)).replace("{{", "{").replace("}}", "}")
    return _gemini(config.RX_CHECK_MODEL, [{"text": text}], 120).get("lines", [])


def suggest(lines: list[str]) -> list[dict]:
    if not lines:
        return []
    return _gemini(config.RX_CHECK_MODEL, [{"text": SUGGEST_PROMPT.replace("{lines}", _numbered(lines))}], 120).get("lines", [])
