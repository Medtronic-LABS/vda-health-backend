"""src/reports/medical-report.controller.ts — @Controller('sessions/:sessionId/reports'), AuthGuard."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.db import get_db
from app.core.errors import bad_request
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import require_identity
from app.core.upload import read_upload
from app.modules.reports import service

router = APIRouter()
BASE = "/sessions/{session_id}/reports"
NO_STORE = {"Cache-Control": "private, no-store"}


def _correlation(request: Request) -> str:
    return str(
        getattr(request.state, "correlation_id", None) or request.headers.get("x-correlation-id") or "report-action"
    )


@router.post(BASE, status_code=201)
async def upload(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    fields, file = await read_upload(request)
    if fields.get("report_consent") != "true":
        raise bad_request("REPORT_UPLOAD_CONSENT_REQUIRED")
    language = fields.get("language") or "hi"
    body = await service.upload(db, session_id, identity, file, language, _correlation(request))
    return JSONResponseJS(body, 201, headers=NO_STORE)


@router.get(BASE)
async def list_reports(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await service.list_reports(db, session_id, identity), headers=NO_STORE)


@router.get(BASE + "/{rid}/source")
async def source(session_id: str, rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)
    data, mime, filename = await service.source_file(db, session_id, rid, identity, _correlation(request))
    return Response(
        content=data,
        headers={
            "Content-Type": mime,
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(BASE + "/{rid}")
async def detail(session_id: str, rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await service.detail(db, session_id, rid, identity), headers=NO_STORE)


@router.post(BASE + "/{rid}/confirm-replacement", status_code=201)
async def confirm_replacement(
    session_id: str, rid: str, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponseJS:
    identity = await require_identity(request)
    body = await service.confirm_replacement(db, session_id, rid, identity, _correlation(request))
    return JSONResponseJS(body, 201, headers=NO_STORE)


@router.delete(BASE + "/{rid}")
async def remove(session_id: str, rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await service.remove(db, session_id, rid, identity, _correlation(request)))
