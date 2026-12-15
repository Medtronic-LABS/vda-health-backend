"""Gemini as the directions agent's brain (optional, DIRECTIONS_GEMINI_ENABLED).

Same keys, model and timeout as the backend's chat (GEMINI_API_KEY / GEMINI_API_KEY_1..4, GEMINI_MODEL,
GEMINI_TIMEOUT_MS); the next key is tried when one is refused or times out. The key goes in the x-goog-api-key header,
never in the URL, so it cannot end up in a log.

The model gets the patient's question with village names masked, what the rules understood, and five tools that
return our own facts. It writes a short answer; the agent's checker then accepts it or replaces it with the built-in
answer. Runs in a worker thread (the router calls the agent through asyncio.to_thread), so the HTTP client is sync.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

from app.modules.directions.agent import Tool
from app.modules.directions.service import Json

logger = logging.getLogger("DirectionsGemini")

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_ROUNDS = 4
RETRY_STATUSES = {429, 500, 502, 503, 504}

SYSTEM = (
    "You are Sehat Saathi, a health helper for village patients in Faridabad district, Haryana. You answer one "
    "question about where to go for care and how to get there. Rules: (1) Use only facts the tools return: never "
    "name a hospital, number, phone, timing, fee, service or landmark the tools did not give you. (2) If the tools "
    "do not have the answer (opening hours, fees, services such as ECG), say plainly that we do not know it yet and "
    "suggest calling the centre's number from the tools. (3) Never give medicine names or doses. (4) Prefer the "
    "nearest government centre of the right level. For 'another centre', use next_centre: it skips the centres in "
    "alreadyShown. (5) Simple, warm, spoken Hindi a village elder understands, at most 3 short sentences; distances "
    "and times as the tools wrote them. (6) For Ayushman (PM-JAY) questions, say only what factsSoFar says about the "
    "official list and its date, and suggest the Ayushman helpline 14555 to confirm. (7) Reply only with JSON: "
    '{"hi": "<Hindi answer>", "en": "<the same in simple English>"}.'
)

_NEED = {
    "type": "STRING",
    "enum": ["routine", "doctor", "hospital", "emergency"],
    "description": "routine: BP/sugar check, medicines; doctor: see a doctor (PHC or above); hospital: admission, "
    "X-ray, specialist (CHC or above); emergency: CHC or above now",
}
_ID = {"type": "OBJECT", "properties": {"facility_id": {"type": "STRING"}}, "required": ["facility_id"]}
TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "nearest_centre",
                "description": "The nearest suitable government centre for a need, from the patient's village "
                "(already known to the tool), with road distance, travel time and phone.",
                "parameters": {"type": "OBJECT", "properties": {"need": _NEED}, "required": ["need"]},
            },
            {
                "name": "next_centre",
                "description": "The next nearest suitable centre for a need that the patient has not been shown yet.",
                "parameters": {"type": "OBJECT", "properties": {"need": _NEED}, "required": ["need"]},
            },
            {
                "name": "route_to_centre",
                "description": "Distance, travel time and phone for one centre, by its id.",
                "parameters": _ID,
            },
            {
                "name": "centre_details",
                "description": "What we know about one centre: name, level, phone, government or not, Ayushman "
                "(PM-JAY) listed. Timings and services are not known yet.",
                "parameters": _ID,
            },
            {
                "name": "find_centre",
                "description": "Find a centre the patient named (e.g. 'Ballabgarh hospital').",
                "parameters": {"type": "OBJECT", "properties": {"name": {"type": "STRING"}}, "required": ["name"]},
            },
        ]
    }
]

Post = Callable[[str, Json, str, float], Json]


def _post_json(url: str, body: Json, api_key: str, timeout: float) -> Json:
    with httpx.Client(timeout=timeout) as client:
        res = client.post(url, json=body, headers={"x-goog-api-key": api_key})
    if res.status_code >= 400:
        raise httpx.HTTPStatusError(f"Gemini status {res.status_code}", request=res.request, response=res)
    data = res.json()
    if not isinstance(data, dict):
        raise ValueError("Gemini reply is not an object")
    return data


def parse_reply(text: str) -> dict[str, str]:
    """{"hi", "en"} from the model's text, which may wrap the JSON in a code fence."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("model reply has no JSON")
    data = json.loads(match.group(0))
    if not isinstance(data, dict) or not isinstance(data.get("hi"), str) or not data["hi"].strip():
        raise ValueError("model reply has no Hindi answer")
    return {"hi": data["hi"].strip(), "en": str(data.get("en") or "").strip()}


def _retryable(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in RETRY_STATUSES
    return isinstance(error, httpx.TransportError)


class GeminiBrain:
    def __init__(self, keys: list[tuple[int, str]], model: str, timeout: float = 10.0, post: Post = _post_json) -> None:
        if not keys:
            raise ValueError("no Gemini key")
        self.keys, self.model, self.timeout, self._post = keys, model, timeout, post

    def _generate(self, body: Json) -> Json:
        """One model call; the next key is tried when a key is refused, rate-limited or times out."""
        last: Exception | None = None
        for slot, key in self.keys:
            try:
                return self._post(URL.format(model=self.model), body, key, self.timeout)
            except Exception as error:
                if not _retryable(error):
                    raise
                logger.warning(
                    "[DirectionsGemini] keySlot=%s failed (%s), trying the next key", slot, type(error).__name__
                )
                last = error
        assert last is not None
        raise last

    def answer(self, question: str, context: Json, tools: dict[str, Tool]) -> Json:
        """question: already masked. tools: {name: fn(arg) -> facts}. Returns {"hi", "en", "calls"}."""
        prompt = f"Patient's question: {question}\nWhat we understood: {json.dumps(context, ensure_ascii=False)}"
        contents: list[Json] = [{"role": "user", "parts": [{"text": prompt}]}]
        calls: list[str] = []
        for _ in range(MAX_ROUNDS):
            body = {
                "systemInstruction": {"parts": [{"text": SYSTEM}]},
                "contents": contents,
                "tools": TOOLS,
                "generationConfig": {  # 3.5 Flash thinks first; at 600 tokens the thinking used 573 and cut the reply
                    "temperature": 0.2,
                    "maxOutputTokens": 2048,
                    "thinkingConfig": {"thinkingLevel": "low"},
                },
            }
            data = self._generate(body)
            candidates: list[Any] = data.get("candidates") or [{}]
            parts: list[Json] = (candidates[0].get("content") or {}).get("parts") or []
            asked = [p["functionCall"] for p in parts if "functionCall" in p]
            if not asked:
                text = "".join(str(p.get("text", "")) for p in parts)
                return {**parse_reply(text), "calls": calls}
            contents.append({"role": "model", "parts": parts})
            replies = []
            for call in asked:
                name, args = str(call.get("name")), call.get("args") or {}
                fn = tools.get(name)
                values = [str(v) for v in args.values()]
                result = fn(values[0]) if fn and len(values) == 1 else {"status": "unknown_tool"}
                calls.append(f"{name}({', '.join(values)})")
                replies.append({"functionResponse": {"name": name, "response": {"result": result}}})
            contents.append({"role": "user", "parts": replies})
        raise RuntimeError("model did not finish in time")
