"""GET /metrics (outside the /api/v1 prefix). Telemetry endpoints are ported in Phase 2, group 7."""

from fastapi import APIRouter
from starlette.responses import Response

from app.modules.observability.metrics import metrics

router = APIRouter()


@router.get("/metrics")
async def get_metrics() -> Response:
    return Response(metrics.prometheus_text(), headers={"content-type": "text/plain; version=0.0.4; charset=utf-8"})
