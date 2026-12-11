"""Guards and the idempotency interceptor.

Ported from:
  src/auth/worker-role.guard.ts                    require_worker_role()
  src/common/guards/tenant-rate-limiter.guard.ts   rate_limit()
  src/common/idempotency.interceptor.ts            run_idempotent()

Redis keys and hashes are byte-identical to the old backend so the two can share Redis during the QA switch-over.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Request
from starlette.responses import Response

from app.core.config import get_settings
from app.core.errors import HttpError, bad_request, conflict, forbidden
from app.core.jsjson import JSONResponseJS, js_stringify, to_jsonable
from app.core.redis import get_redis
from app.core.security.identity import HostIdentity

logger = logging.getLogger("TenantRateLimiterGuard")


def require_worker_role(identity: HostIdentity) -> None:
    """WorkerRoleGuard: keeps mobile identities away from worker/admin routes."""
    if identity is None or identity.auth_type == "MOBILE" or identity.worker_role not in ("ASHA", "ANM", "CHO"):
        raise forbidden("WORKER_ROLE_REQUIRED")


def require_clinical_escalation_access(identity: HostIdentity | None) -> None:
    """ClinicalEscalationAccessGuard (src/escalation/clinical-escalation-access.guard.ts): the development admin, or
    a host-provided review scope. With dev auth enabled every authenticated identity passes, patients included."""
    if identity is None:
        raise forbidden("Clinical escalation access denied.")
    if get_settings().dev_auth_enabled:
        return
    if "clinical_escalation_review" in identity.scopes or "admin" in identity.scopes:
        return
    raise forbidden("Clinical escalation review scope is required.")


def express_ip(request: Request) -> str | None:
    """req.ip as Express reports it on a dual-stack listener (trust proxy off): IPv4 peers appear as ::ffff:a.b.c.d."""
    if request.client is None:
        return None
    host = request.client.host
    if host and ":" not in host and host.count(".") == 3:
        return f"::ffff:{host}"
    return host


def original_url(request: Request) -> str:
    url = request.url.path
    if request.url.query:
        url += "?" + request.url.query
    return url


def set_header_later(request: Request, key: str, value: str) -> None:
    """Headers set before a possible exception. Added to the success response and to the error response alike."""
    pending: dict[str, str] = getattr(request.state, "pending_headers", None) or {}
    pending[key] = value
    request.state.pending_headers = pending


async def rate_limit(request: Request) -> None:
    """TenantRateLimiterGuard."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    url = original_url(request)
    is_session_create = url.endswith("/sessions") or ("/sessions" in url and "/turns" not in url)
    is_mobile_auth = "/auth/signup" in url or "/auth/login" in url
    limit = (
        settings.mobile_auth_max_requests
        if is_mobile_auth
        else settings.rate_limit_session_max_requests
        if is_session_create
        else settings.rate_limit_tenant_max_requests
    )
    window = settings.rate_limit_window_seconds
    rate_type = "mobile-auth" if is_mobile_auth else "session" if is_session_create else "turn"

    # req.tenantId / req.sessionId are never set in the old app, so these fall through to header/ip.
    header_tenant = request.headers.get("x-tenant-id")
    header_auth = request.headers.get("authorization")
    ip = express_ip(request)
    raw_id = (ip or "anonymous") if is_mobile_auth else (header_tenant or header_auth or ip or "anonymous")
    hashed = hashlib.sha256(f"{rate_type}:{raw_id}".encode()).hexdigest()[:32]
    key = f"vda:rate:{rate_type}:{hashed}"
    redis = get_redis()
    try:
        count = await redis.incr(key)
        ttl = await redis.ttl(key)
        if ttl < 0:
            await redis.expire(key, window)
            ttl = window
        remaining = max(0, limit - count)
        reset_epoch = math.ceil(time.time()) + ttl
        set_header_later(request, "X-RateLimit-Limit", str(limit))
        set_header_later(request, "X-RateLimit-Remaining", str(remaining))
        set_header_later(request, "X-RateLimit-Reset", str(reset_epoch))
        if count > limit:
            logger.warning("[RateLimit] Rate limit exceeded type=%s count=%s limit=%s", rate_type, count, limit)
            raise HttpError(
                {"code": "TOO_MANY_REQUESTS", "message": "TOO_MANY_REQUESTS", "error": "TOO_MANY_REQUESTS"}, 429
            )
    except HttpError:
        raise
    except Exception as exc:
        logger.warning("[RateLimit] Redis execution error: %s", exc)
        if not is_mobile_auth and settings.rate_limit_fail_open:
            logger.warning("[RateLimit] Failing open as configured.")
            return
        raise HttpError(
            {
                "code": "RATE_LIMITER_UNAVAILABLE",
                "message": "RATE_LIMITER_UNAVAILABLE",
                "error": "RATE_LIMITER_UNAVAILABLE",
            },
            503,
        ) from None


async def run_idempotent(
    request: Request,
    identity: HostIdentity | None,
    raw_body: Any,
    handler: Callable[[], Awaitable[Any]],
    success_status: int = 201,
) -> Response:
    """IdempotencyInterceptor around a POST handler. `raw_body` is the parsed JSON body as received (pre-validation).

    Runs after guards and before validation, as in NestJS: a missing Idempotency-Key fails before the body is checked.
    """
    if request.method != "POST":
        return JSONResponseJS(to_jsonable(await handler()), status_code=success_status)
    key = request.headers.get("idempotency-key")
    if not key:
        raise bad_request("INVALID_REQUEST")
    settings = get_settings()
    redis = get_redis()
    body = raw_body if raw_body else {}
    request_body = js_stringify(body)
    report_turn = isinstance(body, dict) and isinstance(body.get("report_id"), str)
    request_hash = hashlib.sha256(request_body.encode()).hexdigest()
    scope = js_stringify(
        [
            original_url(request),
            identity.tenant_id if identity else None,
            identity.external_id if identity else None,
            key,
        ]
    )
    scope_hash = hashlib.sha256(scope.encode()).hexdigest()
    cache_key = f"idempotency:session:{scope_hash}"
    lock_key = f"lock:idempotency:{scope_hash}"
    owner = str(uuid.uuid4())

    def replay(record_json: str) -> Response:
        cached = json.loads(record_json)
        if cached["requestHash"] != request_hash:
            raise conflict("IDEMPOTENCY_CONFLICT")
        response = JSONResponseJS(cached["responseBody"], status_code=cached["responseStatus"])
        response.headers["X-Idempotent-Replay"] = "true"
        return response

    cached = None if report_turn else await redis.get(cache_key)
    if cached:
        return replay(cached)

    if not await redis.acquire_lock(lock_key, owner, 10):
        if report_turn:
            raise conflict("TURN_IN_PROGRESS", code="TURN_IN_PROGRESS")
        waited = 0
        while waited < settings.idempotency_wait_timeout_ms:
            await asyncio.sleep(0.1)
            waited += 100
            completed = await redis.get(cache_key)
            if completed:
                return replay(completed)
        raise conflict("TURN_IN_PROGRESS", code="TURN_IN_PROGRESS")

    try:
        result = to_jsonable(await handler())
    except BaseException:
        await redis.release_lock(lock_key, owner)
        raise
    if report_turn:
        await redis.release_lock(lock_key, owner)
    else:
        record = js_stringify({"requestHash": request_hash, "responseStatus": success_status, "responseBody": result})
        await redis.set(cache_key, record, settings.idempotency_ttl_seconds)
        await redis.release_lock(lock_key, owner)
    return JSONResponseJS(result, status_code=success_status)
