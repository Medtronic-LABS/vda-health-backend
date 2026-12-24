"""Directions: which government centre to go to, and how to get there. Not in the NestJS backend (a new module).

    GET  /directions/villages?query=harfla        the village search box
    GET  /directions/nearby?villageCode=63510     every centre near the village, nearest first
    POST /directions                              one answer: centre, distance, time, steps, map line
    POST /directions/ask                          the agent: the patient's own question, a short checked answer
    GET  /directions/gates?facilityId=FBD-078     may this login save the centre's gate; readings so far
    POST /directions/gates                        a health worker at the gate saves where it is (gates.py)
    POST /directions/gates/landmarks              ... and says what is next to it ("बस अड्डे के सामने")

Any signed-in user (patient, ASHA, staff). Nothing about the patient is stored: only gate readings, by health
workers. The village and a GPS point are used only to find the centre: they are never logged (village search is a
GET, so run uvicorn with --no-access-log, as the Dockerfile does) and never sent to a model. The work is CPU-bound
name matching, so it runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from app.core.body import read_body
from app.core.config import get_settings
from app.core.errors import bad_request, forbidden, not_found
from app.core.jsjson import JSONResponseJS
from app.core.security.guards import rate_limit
from app.core.security.identity import require_identity
from app.modules.directions.agent import MAX_EXCLUDE, MAX_QUESTION, DirectionsAgent, describe
from app.modules.directions.answers import DirectionsAnswers
from app.modules.directions.gates import (
    GOOD_ACCURACY_M,
    TOO_FAR_KM,
    GateStore,
    add_landmark_rows,
    landmark_rows,
    may_save,
    metres,
    new_row,
    understand_landmarks,
)
from app.modules.directions.gemini import GeminiBrain
from app.modules.directions.service import NEEDS, DirectionsService, Json

logger = logging.getLogger("Directions")
router = APIRouter()

MAX_QUERY = 60
MAX_CODE = 20
MAX_SAID = 300  # what a health worker said about the gate's surroundings


@lru_cache(maxsize=1)
def get_agent() -> DirectionsAgent:
    """The data is read once per process (about 0.4 s and about 140 MB of memory)."""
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


@router.post("/directions/locate")
async def locate(request: Request) -> JSONResponseJS:
    """The village the phone is in. The position comes in the body (never in the URL, so never in a log)."""
    await require_identity(request)
    gps = _gps(await _object(request))
    if gps is None:
        raise bad_request("gps is required")
    result = await asyncio.to_thread(get_agent().answers.locate, gps["lat"], gps["lon"], gps["accuracy"])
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


def _gates() -> GateStore | None:
    path = get_settings().directions_gate_file
    return GateStore(Path(path)) if path else None


def _centre(facility_id: str | None) -> Json:
    if not facility_id:
        raise bad_request("facilityId is required")
    centre = get_agent().answers.service.facilities.get(facility_id)
    if centre is None:
        raise not_found("Centre not found")
    return centre


@router.get("/directions/gates")
async def gate_status(request: Request) -> JSONResponseJS:
    identity = await require_identity(request)
    centre = _centre((request.query_params.get("facilityId") or "").strip()[:MAX_CODE] or None)
    store = _gates()
    if store is None or not may_save(identity, get_settings().directions_gate_savers):
        return JSONResponseJS({"allowed": False})
    status = await asyncio.to_thread(store.status, centre["id"])
    landmarks = get_settings().directions_landmark_file is not None
    return JSONResponseJS({"allowed": True, "landmarks": landmarks, **status})


@router.post("/directions/gates")
async def save_gate(request: Request) -> JSONResponseJS:
    """The reading comes in the body, unrounded: it is the gate's position, saved on purpose by a health worker."""
    identity = await require_identity(request)
    store = _gates()
    if store is None or not may_save(identity, get_settings().directions_gate_savers):
        raise forbidden("GATE_SAVER_REQUIRED")
    body = await _object(request)
    centre = _centre(_text(body, "facilityId", MAX_CODE))
    gps = _gps(body)
    if gps is None or gps["accuracy"] is None:
        raise bad_request("gps with lat, lon and accuracy is required")
    if gps["accuracy"] > GOOD_ACCURACY_M:
        return JSONResponseJS({"saved": False, "reason": "weak_gps", "accuracyM": round(gps["accuracy"])})
    away = None
    if isinstance(centre.get("lat"), (int, float)) and isinstance(centre.get("lon"), (int, float)):
        away = metres(gps["lat"], gps["lon"], centre["lat"], centre["lon"])
        if away > TOO_FAR_KM * 1000:
            return JSONResponseJS({"saved": False, "reason": "too_far", "distanceM": round(away)})
    row = new_row(centre["id"], gps["lat"], gps["lon"], gps["accuracy"], identity)
    await asyncio.to_thread(store.add, row)
    status = await asyncio.to_thread(store.status, centre["id"])
    logger.info("[Directions] gate saved for %s (%s readings)", centre["id"], status["readings"])  # never the position
    return JSONResponseJS({"saved": True, "distanceM": None if away is None else round(away), **status})


@router.post("/directions/gates/landmarks")
async def save_gate_landmarks(request: Request) -> JSONResponseJS:
    """What is next to the gate, as a health worker said it ("बस अड्डे के सामने, मंदिर के पास"). save false: what was
    understood, for the worker to check; save true: written for the pipeline (raw/field/landmarks_app.csv format),
    spoken to patients after a person has looked at it and the directions data is rebuilt."""
    identity = await require_identity(request)
    path = get_settings().directions_landmark_file
    if path is None or not may_save(identity, get_settings().directions_gate_savers):
        raise forbidden("GATE_SAVER_REQUIRED")
    body = await _object(request)
    centre = _centre(_text(body, "facilityId", MAX_CODE))
    said = _text(body, "said", MAX_SAID)
    if said is None:
        raise bad_request("said is required")
    found = understand_landmarks(said)
    if not found:
        return JSONResponseJS({"saved": False, "reason": "not_understood", "landmarks": []})
    if body.get("save") is not True:
        return JSONResponseJS({"saved": False, "landmarks": found})
    rows = landmark_rows(centre["id"], found, identity)
    await asyncio.to_thread(add_landmark_rows, Path(path), rows)
    logger.info("[Directions] %s gate landmark(s) saved for %s", len(rows), centre["id"])  # never the words
    return JSONResponseJS({"saved": True, "landmarks": found})
