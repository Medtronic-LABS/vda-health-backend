"""src/sessions/sessions.controller.ts"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.body import read_body
from app.core.config import get_settings
from app.core.db import get_db
from app.core.jsjson import js_iso
from app.core.security.guards import rate_limit, run_idempotent
from app.core.security.identity import require_identity
from app.core.validation import validate_body
from app.modules.sessions import service
from app.modules.sessions.dto import CreateSessionDto

router = APIRouter()


@router.post("/sessions", status_code=201)
async def create(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)
    await rate_limit(request)
    raw = await read_body(request)

    async def handler() -> dict[str, object]:
        dto = validate_body(CreateSessionDto, raw)
        session = await service.create_session(db, dto, identity, request.state.correlation_id)
        return {
            "session_id": str(session.id),
            "subject_abha_ref": session.subject_abha_ref,
            "speaker": session.speaker,
            "context_loaded": True,
            "context_completeness": get_settings().context_completeness,
            "expires_at": js_iso(session.absolute_expires_at),
            "capabilities": {"voice": True, "text": True, "streaming": False},
        }

    return await run_idempotent(request, identity, raw, handler)


@router.post("/sessions/{session_id}/close", status_code=204)
async def close(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)
    await service.close_session(db, session_id, identity, request.state.correlation_id)
    return Response(status_code=204)
