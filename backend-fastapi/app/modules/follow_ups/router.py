"""src/follow-ups/follow-up.controller.ts"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.db import get_db
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import require_identity
from app.core.validation import Dto, Field, IsBoolean, validate_body
from app.modules.follow_ups import service

RecordFollowUpAttendanceDto = Dto("RecordFollowUpAttendanceDto", [Field("attended", [IsBoolean()])])
router = APIRouter()


@router.get("/sessions/{session_id}/follow-ups")
async def list_follow_ups(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(
        await service.list_for_session(service.FollowUpStore(db), identity.tenant_id, session_id, identity.external_id)
    )


@router.post("/sessions/{session_id}/follow-ups/{follow_up_id}/attendance", status_code=201)
async def attendance(
    session_id: str, follow_up_id: str, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponseJS:
    identity = await require_identity(request)
    dto = validate_body(RecordFollowUpAttendanceDto, await read_body(request))
    return JSONResponseJS(
        await service.record_attendance(
            service.FollowUpStore(db),
            identity.tenant_id,
            session_id,
            follow_up_id,
            dto["attended"],
            identity.external_id,
        ),
        status_code=201,
    )
