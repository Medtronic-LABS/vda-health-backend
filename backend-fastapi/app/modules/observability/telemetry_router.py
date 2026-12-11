"""src/observability/telemetry.controller.ts: GET /telemetry/traces, GET /telemetry/cost-summary (no guard in the old
code; access hardening is pending sign-off, docs/migration-guide.md §9)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request

from app.core.jsjson import JSONResponseJS
from app.modules.observability.tracer import tracer

router = APIRouter()


def _parse_int(value: str) -> int | None:
    """parseInt(value, 10): leading whitespace, optional sign, leading digits; NaN -> None."""
    m = re.match(r"^[\s ﻿]*([+-]?\d+)", value)
    return int(m.group(1)) if m else None


@router.get("/telemetry/traces")
async def traces(request: Request) -> JSONResponseJS:
    limit = request.query_params.get("limit")
    parsed = 20
    if limit:
        n = _parse_int(limit)
        parsed = max(1, min(100, n or 20))  # `parseInt(...) || 20`: NaN and 0 both fall back to 20
    return JSONResponseJS(tracer().get_recent_traces(parsed))


@router.get("/telemetry/cost-summary")
async def cost_summary() -> JSONResponseJS:
    return JSONResponseJS(tracer().get_cost_summary())
