"""Read prescription photos with a vision model (Gemini) and save one JSON per card.

Only MASKED photos may be sent (name, relative and address blacked out by tools/mask_opd_card.py).
Usage (app image, key from the environment):
  python rx_extract.py <model> <masked_dir> <out_dir>      e.g. gemini-3.5-flash-lite /masked /runs
"""
from __future__ import annotations   # also runs on the Mac's older Python (tools/rx_extract_local.py)

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
import http.client
import socket

PROMPT = """You read a photo of a doctor's OPD card (an Indian outpatient prescription, handwritten in English).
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


def call(model: str, image: bytes, key: str, thinking: str | None = None) -> tuple[dict, dict]:
    body = {"contents": [{"role": "user", "parts": [
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(image).decode()}},
        {"text": PROMPT}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    if thinking:                                   # thinking benchmark: minimal | low | medium | high
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
    if os.environ.get("RX_MEDIA_RESOLUTION"):      # image benchmark: MEDIA_RESOLUTION_LOW | _MEDIUM | _HIGH
        body["generationConfig"]["mediaResolution"] = os.environ["RX_MEDIA_RESOLUTION"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"   # key in a header, never the URL (an error message once saved it)
    for attempt in range(6):
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=420) as r:   # "thinking" models can take minutes
                d = json.load(r)
            text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
            return json.loads(text[text.find("{"): text.rfind("}") + 1]), d.get("usageMetadata", {})
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if e.code == 429 and "quota" in detail.lower():
                raise SystemExit(f"{model}: quota used up for this key (no retries): {detail[:200]}")
            if e.code in (429, 500, 503) and attempt < 5:
                time.sleep(15 * (attempt + 1))
                continue
            raise
        except (TimeoutError, socket.timeout, http.client.RemoteDisconnected, urllib.error.URLError,
                ConnectionError) as e:   # dropped connection or no answer in time: try again
            if attempt < 3:
                time.sleep(10)
                continue
            raise


def main(model, masked_dir, out_dir, thinking=None):
    key = os.environ["GEMINI_API_KEY"]
    tag = os.environ.get("RX_RUN_TAG", "")         # e.g. "+clahe": which image variant / setting this run used
    out = os.path.join(out_dir, model + (f"@{thinking}" if thinking else "") + tag)
    os.makedirs(out, exist_ok=True)
    for f in sorted(x for x in os.listdir(masked_dir) if x.startswith("card") and x.endswith(".jpg")):
        target = os.path.join(out, f.replace(".jpg", ".json"))
        if os.path.exists(target) and "error" not in json.load(open(target)).get("_meta", {}):
            continue   # done already; failed cards are retried
        t = time.time()
        try:
            result, usage = call(model, open(os.path.join(masked_dir, f), "rb").read(), key, thinking)
            result["_meta"] = {"model": model, "thinking": thinking or "default", "seconds": round(time.time() - t, 1),
                               "usage": usage}
        except Exception as e:  # keep going; the failure is recorded
            result = {"_meta": {"model": model, "error": f"{type(e).__name__}: {e}"[:300]}}
        json.dump(result, open(target, "w"), indent=1, ensure_ascii=False)
        print(model, f, result["_meta"].get("seconds"), result["_meta"].get("error", ""), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:5])
