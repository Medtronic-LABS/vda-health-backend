"""src/abdm/controllers/abdm-hiu-callback.controller.ts. The controller path `api/v3/hiu` sits under the global
prefix, so the routes are /api/v1/api/v3/hiu/... (as the running old app serves them). No guard."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request

from app.core.body import read_body
from app.core.jsjson import JSONResponseJS
from app.modules.clinical.health_records import abdm_health_record_service
from app.modules.clinical.jsvalue import truthy

router = APIRouter()
logger = logging.getLogger("AbdmHiuCallbackController")


def _accepted(request_id: str | None) -> JSONResponseJS:
    body: dict[str, Any] = {"status": "ACCEPTED"}
    if request_id is not None:  # an undefined requestId is dropped by JSON.stringify
        body["requestId"] = request_id
    return JSONResponseJS(body, 202)


def _keys(body: Any) -> str:
    """Object.keys(body || {}).join(',')"""
    if isinstance(body, dict):
        return ",".join(body.keys())
    if isinstance(body, list):
        return ",".join(str(i) for i in range(len(body)))
    if isinstance(body, str) and body:
        return ",".join(str(i) for i in range(len(body)))
    return ""


def _simple(path: str, label: str) -> None:
    @router.post(f"/api/v3/hiu/{path}", status_code=202)
    async def handler(request: Request) -> JSONResponseJS:
        request_id = request.headers.get("request-id")
        body = await read_body(request)
        logger.info("[HIU_CALLBACK] %s callback received requestId=%s keys=%s", label, request_id, _keys(body))
        return _accepted(request_id)

    handler.__name__ = f"hiu_{path.replace('/', '_').replace('-', '_')}"


_simple("consent/request/on-init", "Consent init")
_simple("consent/request/notify", "Consent notification")
_simple("consent/on-fetch", "Consent on-fetch")
_simple("health-information/on-request", "Health info on-request")


@router.post("/api/v3/hiu/data/notification", status_code=202)
async def data_notification(request: Request) -> JSONResponseJS:
    request_id = request.headers.get("request-id")
    body = await read_body(request)
    data = body if isinstance(body, dict) else {}
    logger.info("[HIU_CALLBACK] Data push notification received transactionId=%s", data.get("transactionId"))
    if truthy(data.get("transactionId")) and truthy(data.get("entries")):  # JS truthiness: [] is truthy
        await abdm_health_record_service().process_pushed_data_notification(data)
    return _accepted(request_id)
