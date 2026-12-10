"""Gemini client (key in a header, never the URL). Returns raw text; validation is in answering.py."""
import json
import re
import time

import httpx

from .. import config
from ..util import log

RETRY_STATUS = {429, 500, 503, 504}


class LLMError(Exception):
    pass


def available() -> bool:
    return config.LLM_PROVIDER == "gemini" and bool(config.GEMINI_API_KEY)


def generate(system: str, user: str, trace: dict | None = None) -> str:
    if not available():
        raise LLMError("No LLM configured")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{config.GEMINI_MODEL}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": config.LLM_MAX_TOKENS,
                             "responseMimeType": "application/json"},
    }
    for attempt in range(config.LLM_RETRIES + 1):
        try:
            r = httpx.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body,
                           timeout=config.LLM_TIMEOUT)
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini request failed: {type(exc).__name__}") from exc
        if trace is not None:
            trace.setdefault("llm_http", []).append(r.status_code)
        if r.status_code in RETRY_STATUS and attempt < config.LLM_RETRIES:
            log.warning("Gemini returned %s, retrying", r.status_code)
            time.sleep(2 ** attempt)
            continue
        break
    if r.status_code != 200:
        raise LLMError(f"Gemini returned {r.status_code}")
    try:
        parts = r.json()["candidates"][0].get("content", {}).get("parts", [])
    except (KeyError, IndexError, ValueError) as exc:
        raise LLMError("Unexpected Gemini response") from exc
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise LLMError("Gemini returned no text")
    return text


def parse_json(text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    return json.loads(cleaned[start:end + 1])
