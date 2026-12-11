"""Root and health endpoints.

GET /api/v1              src/app.controller.ts getHello() -> "Hello World!" (text/html, as Express sends strings)
GET /api/v1/health       src/app.controller.ts getHealth()           (registered first in Nest, so this one wins)
GET /api/v1/health/liveness, /readiness   src/health/health-diagnostics.*
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from sqlalchemy import text
from starlette.responses import HTMLResponse

from app.core.config import get_settings
from app.core.db import engine
from app.core.jsjson import JSONResponseJS, js_iso
from app.core.redis import get_redis

router = APIRouter()
_START = time.time()
_readiness_cache: dict[str, Any] = {"value": None, "at": 0.0}


async def _check() -> tuple[str, str]:
    db_status, redis_status = "healthy", "healthy"
    try:
        async with engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        db_status = "unhealthy"
    try:
        if await get_redis().ping() != "PONG":
            raise RuntimeError("Redis ping returned non-PONG result")
    except Exception:
        redis_status = "unhealthy"
    return db_status, redis_status


def _overall(db_status: str, redis_status: str) -> str:
    if db_status == "unhealthy":
        return "unhealthy"
    return "degraded" if redis_status == "unhealthy" else "ok"


@router.get("")
async def hello() -> HTMLResponse:
    return HTMLResponse("Hello World!", headers={"content-type": "text/html; charset=utf-8"})


@router.get("/health")
async def health() -> JSONResponseJS:
    db_status, redis_status = await _check()
    overall = _overall(db_status, redis_status)
    payload = {"status": overall, "services": {"database": db_status, "redis": redis_status}}
    return JSONResponseJS(payload, status_code=503 if overall == "unhealthy" else 200)


@router.get("/health/liveness")
async def liveness() -> JSONResponseJS:
    return JSONResponseJS(
        {"status": "ok", "uptimeSeconds": int(time.time() - _START), "timestamp": js_iso(datetime.now(UTC))}
    )


@router.get("/health/readiness")
async def readiness() -> JSONResponseJS:
    now_ms = time.time() * 1000
    cached = _readiness_cache["value"]
    if cached is None or now_ms - _readiness_cache["at"] >= get_settings().health_cache_ttl_ms:
        db_status, redis_status = await _check()
        cached = {
            "status": _overall(db_status, redis_status),
            "services": {
                "database": db_status,
                "redis": redis_status,
                "abdm_provider": "active" if get_settings().abdm_enabled else "development_fixture",
            },
            "timestamp": js_iso(datetime.now(UTC)),
        }
        _readiness_cache.update(value=cached, at=now_ms)
    return JSONResponseJS(cached, status_code=503 if cached["status"] == "unhealthy" else 200)
