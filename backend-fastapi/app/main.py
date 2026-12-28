"""Application factory. Mirrors src/main.ts + src/app.module.ts.

- Global prefix /api/v1 on everything except /metrics.
- CORS open (app.enableCors()).
- Correlation id middleware on every request (x-correlation-id, generated as "vda-<uuid>" when absent).
- Express routing quirks kept: paths match case-insensitively and with or without a trailing slash; an unknown
  route or method answers 404 "Cannot <METHOD> <url>".
- One exception handler producing the GlobalExceptionFilter envelope.
- Swagger UI at /api/v1/docs and the OpenAPI JSON at /api/v1/docs-json (same paths as @nestjs/swagger).
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from app.core.config import get_settings
from app.core.db import dispose_engine, init_engine
from app.core.errors import HttpError, http_error_handler, not_found
from app.core.redis import init_redis
from app.integrations.cassette import close_http_client
from app.modules.abdm.router import router as abdm_router
from app.modules.audit.service import exporter_loop
from app.modules.auth.router import router as auth_router
from app.modules.chat.router import router as turns_router
from app.modules.directions.router import router as directions_router
from app.modules.escalation.router import router as escalation_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.facilities.router import router as facilities_router
from app.modules.follow_ups.router import router as follow_ups_router
from app.modules.health.router import router as health_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.medications.router import router as medications_router
from app.modules.notifications.router import router as push_router
from app.modules.notifications.service import push_notifications
from app.modules.observability.router import router as metrics_router
from app.modules.observability.telemetry_router import router as telemetry_router
from app.modules.patients.router import router as patients_router
from app.modules.prescriptions.router import router as prescriptions_router
from app.modules.reports.router import router as reports_router
from app.modules.rx import notify as rx_notify
from app.modules.rx.router import router as rx_router
from app.modules.schemes.router import router as schemes_router
from app.modules.sessions.router import router as sessions_router
from app.modules.voice.router import router as voice_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
# httpx logs every request URL at INFO; Gemini REST URLs carry the API key as `?key=`, so keep it quiet.
# (The old backend never logs outbound URLs.)
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    init_engine(settings)
    redis = init_redis(settings)
    stop = asyncio.Event()
    exporter = asyncio.create_task(exporter_loop(stop))  # AuditExporterService timer
    push_notifications.start()  # PushNotificationsService.onModuleInit (30-second flush when FCM is configured)
    rx_notify.start()  # prescription module: patient reminders (only when RX_ENABLED=true)
    try:
        yield
    finally:
        stop.set()
        await exporter
        await push_notifications.stop()
        await rx_notify.stop()
        await close_http_client()
        await redis.close()
        await dispose_engine()


def _case_insensitive_map(templates: list[str]) -> list[tuple[re.Pattern[str], list[str | None]]]:
    """For each route template, a case-insensitive regex and its segments (None where a {param} sits)."""
    out = []
    for t in templates:
        segs = t.split("/")
        parts = [None if s.startswith("{") else s for s in segs]
        rx = "/".join("[^/]+" if p is None else re.escape(p) for p in parts)
        out.append((re.compile(f"^{rx}$", re.IGNORECASE), parts))
    return out


def _canonical_path(case_map: list[tuple[re.Pattern[str], list[str | None]]], path: str) -> str:
    for rx, parts in case_map:
        if rx.match(path):
            segs = path.split("/")
            return "/".join(seg if p is None else p for seg, p in zip(segs, parts, strict=True))
    return path


def create_app() -> FastAPI:
    settings = get_settings()
    prefix = "/" + settings.api_prefix.strip("/")
    app = FastAPI(
        title="VDA Health Backend API",
        description="The API documentation for VDA Health Platform Core",
        version="0.1",
        docs_url=None,
        redoc_url=None,
        openapi_url=f"{prefix}/docs-json",
        redirect_slashes=False,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"], expose_headers=["*"]
    )

    @app.middleware("http")
    async def correlation_and_paths(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # CorrelationIdMiddleware, bound with forRoutes('*'): Nest registers it under the global prefix (and for the
        # prefix-excluded /metrics), so a path outside them gets no correlation id ("unknown" in its error body).
        raw_path = request.scope["path"].lower()
        in_scope = (
            raw_path == prefix.lower()
            or raw_path.startswith(prefix.lower() + "/")
            or raw_path
            in (
                "/metrics",
                "/metrics/",
            )
        )
        correlation_id = (request.headers.get("x-correlation-id") or f"vda-{uuid.uuid4()}") if in_scope else None
        if correlation_id is not None:
            request.state.correlation_id = correlation_id
        # Express strict routing is off: "/x/" routes like "/x".
        path = request.scope["path"]
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/") or "/"
        # Express matches paths case-insensitively: rewrite the fixed segments to the registered spelling.
        request.scope["path"] = _canonical_path(app.state.case_map, path)
        try:
            response = await call_next(request)
        except Exception as exc:  # GlobalExceptionFilter catches everything, unexpected errors included
            response = await http_error_handler(request, exc)
        if correlation_id is not None:
            response.headers["x-correlation-id"] = correlation_id
        for key, value in (getattr(request.state, "pending_headers", None) or {}).items():
            response.headers[key] = value
        return response

    app.add_exception_handler(HttpError, http_error_handler)

    async def starlette_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code in (404, 405):
            url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return await http_error_handler(request, not_found(f"Cannot {request.method} {url}"))
        return await http_error_handler(request, HttpError(str(exc.detail), exc.status_code))

    app.add_exception_handler(StarletteHTTPException, starlette_error)
    app.add_exception_handler(Exception, http_error_handler)

    templates: list[str] = []
    routers = (
        (health_router, prefix),
        (auth_router, prefix),
        (sessions_router, prefix),
        (patients_router, prefix),
        (follow_ups_router, prefix),
        (facilities_router, prefix),
        (directions_router, prefix),  # not in the NestJS backend: facility geocoding and directions
        (schemes_router, prefix),
        (medications_router, prefix),
        (push_router, prefix),
        (prescriptions_router, prefix),
        (reports_router, prefix),
        (knowledge_router, prefix),
        (turns_router, prefix),
        (escalation_router, prefix),
        (evaluation_router, prefix),
        (telemetry_router, prefix),
        (voice_router, prefix),
        (abdm_router, prefix),
        (rx_router, prefix),  # prescription photos with the privacy gateway (off unless RX_ENABLED=true)
        (metrics_router, ""),
    )
    for router, router_prefix in routers:
        app.include_router(router, prefix=router_prefix)
        templates += [router_prefix + r.path for r in router.routes if isinstance(r, Route)]
    # Static segments must win over {params} when both match (Express registration order does the same here).
    templates.sort(key=lambda t: t.count("{"))
    app.state.case_map = _case_insensitive_map(templates)

    @app.get(f"{prefix}/docs", include_in_schema=False)
    async def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url=f"{prefix}/docs-json", title="VDA Health Backend API")

    return app


app = create_app()
