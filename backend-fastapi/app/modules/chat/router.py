"""src/conversations/turns.controller.ts"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.body import read_body
from app.core.db import get_db
from app.core.security.guards import rate_limit, run_idempotent
from app.core.security.identity import require_identity
from app.core.validation import validate_body
from app.modules.chat import turns
from app.modules.chat.dto import CreateTurnDto

router = APIRouter()


@router.post("/sessions/{session_id}/turns", status_code=201)
async def create(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)  # AuthGuard
    await rate_limit(request)  # TenantRateLimiterGuard
    raw = await read_body(request)

    async def handler() -> dict[str, object]:
        dto = validate_body(CreateTurnDto, raw)
        return await turns.execute_turn_pipeline(
            db,
            session_id,
            dto,
            request.headers.get("idempotency-key"),
            identity,
            getattr(request.state, "correlation_id", None) or "unknown",
        )

    return await run_idempotent(request, identity, raw, handler)
