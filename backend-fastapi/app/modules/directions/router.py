"""Directions: which government centre to go to, and how to get there. Not in the NestJS backend (a new module).

    GET  /directions/villages?query=harfla        the village search box
    GET  /directions/nearby?villageCode=63510     every centre near the village, nearest first
    POST /directions                              one answer: centre, distance, time, steps, map line
    POST /directions/ask                          the agent: the patient's own question, a short checked answer

Any signed-in user (patient, ASHA, staff). Nothing is stored. The village and a GPS point are used only to find the
centre: they are never logged (village search is a GET, so run uvicorn with --no-access-log, as the Dockerfile does)
and never sent to a model. The work is CPU-bound name matching, so it runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import math
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Request

from app.core.body import read_body
from app.core.config import get_settings
from app.core.errors import bad_request, not_found
from app.core.jsjson import JSONResponseJS
from app.core.security.guards import rate_limit
from app.core.security.identity import require_identity
from app.modules.directions.agent import MAX_EXCLUDE, MAX_QUESTION, DirectionsAgent, describe
from app.modules.directions.answers import DirectionsAnswers
from app.modules.directions.gemini import GeminiBrain
from app.modules.directions.service import NEEDS, DirectionsService, Json

logger = logging.getLogger("Directions")
router = APIRouter()

MAX_QUERY = 60
MAX_CODE = 20


@lru_cache(maxsize=1)
def get_agent() -> DirectionsAgent:
    """The data is read once per process (about 1.2 MB)."""
    return DirectionsAgent(DirectionsAnswers(DirectionsService()))


def model_brain() -> GeminiBrain | None:
    """Gemini when DIRECTIONS_GEMINI_ENABLED=true and a Gemini key is set; else the built-in brain only."""
    settings = get_settings()
    if not settings.directions_gemini_enabled or not settings.gemini_api_keys:
        return None
    return GeminiBrain(settings.gemini_api_keys, settings.gemini_model, timeout=settings.gemini_timeout_ms / 1000)


def _text(body: Json, key: str, max_len: int) -> str | None:
    value = body.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > max_len:
        raise bad_request(f"{key} must be a string of at most {max_len} characters")
    return value.strip() or None


def _need(body: Json, default: str | None) -> str | None:
    need = body.get("need", default)
    if need is None:
        return None
    if need not in NEEDS:
        raise bad_request(f"need must be one of {', '.join(sorted(NEEDS))}")
    return str(need)


def _flag(body: Json, key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise bad_request(f"{key} must be true or false")
    return value


def _gps(body: Json) -> Json | None:
    gps = body.get("gps")
    if gps is None:
        return None
    if not isinstance(gps, dict):
        raise bad_request("gps must be an object with lat and lon")

    def number(key: str, low: float, high: float, required: bool = True) -> float | None:
        value = gps.get(key)
        if value is None and not required:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or math.isnan(value)
            or not low <= value <= high
        ):
            raise bad_request(f"gps.{key} must be a number from {low:g} to {high:g}")
        return float(value)

    return {
        "lat": number("lat", -90, 90),
        "lon": number("lon", -180, 180),
        "accuracy": number("accuracy", 0, 1e5, False),
    }


async def _object(request: Request) -> Json:
    body: Any = await read_body(request)
    if not isinstance(body, dict):
        raise bad_request("The body must be a JSON object")
    return body


@router.get("/directions/villages")
async def villages(request: Request) -> JSONResponseJS:
    await require_identity(request)
    query = (request.query_params.get("query") or "").strip()
    if not query or len(query) > MAX_QUERY:
        raise bad_request(f"query must be 1 to {MAX_QUERY} characters")
    raw_limit = request.query_params.get("limit") or "6"
    limit = min(max(int(raw_limit), 1), 10) if raw_limit.isdigit() else 6
    return JSONResponseJS(await asyncio.to_thread(get_agent().answers.villages, query, limit))


@router.get("/directions/nearby")
async def nearby(request: Request) -> JSONResponseJS:
    await require_identity(request)
    code = (request.query_params.get("villageCode") or "").strip()
    if not code or len(code) > MAX_CODE:
        raise bad_request("villageCode is required")
    result = await asyncio.to_thread(get_agent().answers.nearby, code)
    if result["status"] != "ok":
        raise not_found("Village not found")
    return JSONResponseJS(result)


@router.post("/directions")
async def directions(request: Request) -> JSONResponseJS:
    await require_identity(request)
    body = await _object(request)
    need = _need(body, "routine") or "routine"
    village_code = _text(body, "villageCode", MAX_CODE)
    village_text = _text(body, "villageText", MAX_QUERY)
    gps = _gps(body)
    if not (village_code or village_text or gps):
        raise bad_request("Give villageCode, villageText or gps")
    result = await asyncio.to_thread(
        get_agent().answers.directions,
        need=need,
        village_code=village_code,
        village_text=village_text,
        gps=gps,
        facility_id=_text(body, "facilityId", MAX_CODE),
        include_private=_flag(body, "includePrivate"),
    )
    return JSONResponseJS(result)


@router.post("/directions/ask")
async def ask(request: Request) -> JSONResponseJS:
    await require_identity(request)
    await rate_limit(request)  # counted like a chat turn: an answer may call the model
    body = await _object(request)
    question = _text(body, "question", MAX_QUESTION * 2)
    if not question:
        raise bad_request("question is required")
    exclude = body.get("exclude") or []
    if not isinstance(exclude, list) or len(exclude) > MAX_EXCLUDE or not all(isinstance(x, str) for x in exclude):
        raise bad_request(f"exclude must be a list of at most {MAX_EXCLUDE} centre ids")
    result = await asyncio.to_thread(
        get_agent().ask,
        question,
        village_code=_text(body, "villageCode", MAX_CODE),
        facility_id=_text(body, "facilityId", MAX_CODE),
        need=_need(body, None),
        include_private=_flag(body, "includePrivate"),
        exclude=exclude,
        brain=model_brain(),
    )
    logger.info("[Directions] ask %s", describe(result))
    return JSONResponseJS(result)
