"""src/escalation/escalation.controller.ts: EscalationController (admin, AuthGuard + ClinicalEscalationAccessGuard)
and PatientClinicalReviewController (AuthGuard)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.body import read_body
from app.core.db import get_db
from app.core.jsjson import JSONResponseJS
from app.core.security.guards import require_clinical_escalation_access, run_idempotent
from app.core.security.identity import HostIdentity, require_identity
from app.core.validation import validate_body
from app.modules.escalation import service
from app.modules.escalation.dto import (
    ReviewClinicalEscalationDto,
    ReviewClinicalResponseDto,
    SendClinicianMessageDto,
)

router = APIRouter()


async def _reviewer(request: Request) -> HostIdentity:
    identity = await require_identity(request)
    require_clinical_escalation_access(identity)
    return identity


@router.get("/admin/escalations")
async def list_(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _reviewer(request)
    q = request.query_params
    return JSONResponseJS(
        await service.list_escalations(db, identity.tenant_id, q.get("status"), q.get("tier"), q.get("ruleId"))
    )


@router.get("/admin/escalations/open-count")  # before /{id}
async def open_count(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _reviewer(request)
    return JSONResponseJS(await service.open_count(db, identity.tenant_id))


@router.get("/admin/escalations/{escalation_id}")
async def get(escalation_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _reviewer(request)
    return JSONResponseJS(await service.get(db, identity.tenant_id, escalation_id))


@router.post("/admin/escalations/{escalation_id}/messages", status_code=201)
async def send_message(escalation_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await _reviewer(request)
    raw = await read_body(request)

    async def handler() -> dict[str, object]:
        dto = validate_body(SendClinicianMessageDto, raw)
        return await service.send_clinician_message(
            db,
            identity.tenant_id,
            escalation_id,
            identity.external_id,
            dto["message"],
            getattr(request.state, "correlation_id", None) or "clinical-review-message",
            request.headers.get("idempotency-key"),
        )

    return await run_idempotent(request, identity, raw, handler)


@router.post("/admin/escalations/{escalation_id}/end-clinical-chat", status_code=201)
async def end_chat(escalation_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await _reviewer(request)
    raw = await read_body(request)

    async def handler() -> dict[str, object]:
        return await service.end_clinical_conversation(db, identity.tenant_id, escalation_id, identity.external_id)

    return await run_idempotent(request, identity, raw, handler)


@router.patch("/admin/escalations/{escalation_id}/review")
async def review(escalation_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _reviewer(request)
    dto = validate_body(ReviewClinicalEscalationDto, await read_body(request))
    return JSONResponseJS(
        await service.review(db, identity.tenant_id, escalation_id, identity, dto["outcome"], dto.get("note"))
    )


@router.patch("/admin/escalations/{escalation_id}/response-review")
async def response_review(escalation_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _reviewer(request)
    dto = validate_body(ReviewClinicalResponseDto, await read_body(request))
    return JSONResponseJS(
        await service.review_response(
            db,
            identity.tenant_id,
            escalation_id,
            identity,
            dto["decision"],
            dto.get("note"),
            dto.get("correctedResponse"),
        )
    )


@router.get("/sessions/{session_id}/clinical-review")
async def clinical_review(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(
        await service.patient_fallback_state(db, identity.tenant_id, session_id, identity.external_id)
    )


@router.post("/sessions/{session_id}/clinical-review/teleconsultation", status_code=201)
async def teleconsultation(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(
        await service.request_teleconsultation(db, identity.tenant_id, session_id, identity.external_id), 201
    )
