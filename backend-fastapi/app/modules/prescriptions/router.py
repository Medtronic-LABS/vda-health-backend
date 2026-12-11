"""src/prescriptions/prescription.controller.ts (3 controllers) and
src/prescription-context/prescription-session-context.controller.ts.

Static segments are registered before `{id}` routes (`current` before nothing else here; `source` is deeper).
"""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.body import read_body
from app.core.db import get_db
from app.core.errors import bad_request, forbidden, not_found
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import HostIdentity, require_identity
from app.core.upload import read_upload
from app.core.validation import validate_body
from app.modules.patients.service import get_patient
from app.modules.prescriptions import context, service
from app.modules.prescriptions.dto import (
    PrescriptionDecisionDto,
    RefreshPrescriptionSessionContextDto,
    VerifyPrescriptionDto,
)
from app.modules.sessions.models import Session

router = APIRouter()

# ---- dev/demo/patients/:patientId/prescriptions -------------------------------------------------------------
DEMO = "/dev/demo/patients/{patient_id}/prescriptions"


async def _demo_ref(db: AsyncSession, identity: HostIdentity, patient_id: str) -> str:
    patient = await get_patient(db, identity.tenant_id, patient_id)
    return f"synthetic:{patient.synthetic_patient_id}"


@router.post(DEMO, status_code=201)
async def demo_upload(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    _fields, file = await read_upload(request)
    if file is None:
        raise bad_request("INVALID_FILE")
    ref = await _demo_ref(db, identity, patient_id)
    return JSONResponseJS(
        await service.upload(db, identity.tenant_id, ref, None, file.buffer, file.originalname, file.mimetype), 201
    )


@router.get(DEMO)
async def demo_list(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    ref = await _demo_ref(db, identity, patient_id)
    return JSONResponseJS(await service.list_prescriptions(db, identity.tenant_id, ref))


@router.post(DEMO + "/{rid}/approve", status_code=201)
async def demo_approve(patient_id: str, rid: str, request: Request) -> JSONResponseJS:
    await require_identity(request)
    service.approve()
    return JSONResponseJS(None, 201)  # unreachable: approval is disabled


# ---- sessions/:sessionId/prescriptions -----------------------------------------------------------------------
PATIENT = "/sessions/{session_id}/prescriptions"


async def _session_ref(db: AsyncSession, identity: HostIdentity, session_id: str) -> str:
    session = (
        await db.execute(
            select(Session).where(
                Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(identity.tenant_id)
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise not_found("SESSION_NOT_FOUND")
    if session.external_id != identity.external_id:
        raise forbidden("TENANT_ACCESS_DENIED")
    if identity.auth_type == "MOBILE":
        subject = f"mobile-user:{identity.mobile_user_id}"
        if not identity.mobile_user_id or identity.subject_abha_ref != subject or session.subject_abha_ref != subject:
            raise forbidden("TENANT_ACCESS_DENIED")
        return subject
    if not session.subject_abha_ref.startswith(("synthetic:", "local-file:", "dev-")):
        raise forbidden("PATIENT_PRESCRIPTION_UPLOAD_REQUIRES_DEVELOPMENT_SESSION")
    return session.subject_abha_ref


@router.post(PATIENT, status_code=201)
async def patient_upload(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    _fields, file = await read_upload(request)
    if file is None:
        raise bad_request("INVALID_FILE")
    ref = await _session_ref(db, identity, session_id)
    return JSONResponseJS(
        await service.upload(db, identity.tenant_id, ref, session_id, file.buffer, file.originalname, file.mimetype),
        201,
    )


@router.get(PATIENT)
async def patient_list(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    ref = await _session_ref(db, identity, session_id)
    return JSONResponseJS(await service.list_for_session(db, identity.tenant_id, ref, session_id))


@router.get(PATIENT + "/current")
async def patient_current(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    ref = await _session_ref(db, identity, session_id)
    return JSONResponseJS(await service.current_session_state(db, identity.tenant_id, ref))


@router.post("/sessions/{session_id}/prescription-context", status_code=204)
async def refresh_context(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)
    dto = validate_body(RefreshPrescriptionSessionContextDto, await read_body(request))
    await context.refresh(db, session_id, identity, dto)
    return Response(status_code=204)


# ---- admin/prescriptions (AuthGuard + WorkerVerificationGuard) -------------------------------------------------


async def _verifier(request: Request) -> HostIdentity:
    """src/prescriptions/worker-verification.guard.ts"""
    identity = await require_identity(request)
    if identity.auth_type == "MOBILE" or not identity.worker_role or identity.worker_role not in ("ASHA", "ANM", "CHO"):
        raise forbidden("PRESCRIPTION_VERIFIER_ROLE_REQUIRED")
    return identity


def _correlation(request: Request) -> str:
    return str(
        getattr(request.state, "correlation_id", None)
        or request.headers.get("x-correlation-id")
        or "prescription-review"
    )


@router.get("/admin/prescriptions")
async def worklist(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _verifier(request)
    status = request.query_params.get("status") or None
    return JSONResponseJS(await service.worklist(db, identity.tenant_id, status))


@router.get("/admin/prescriptions/{rid}/source")
async def source(rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await _verifier(request)
    data, mime, filename = await service.source(db, identity.tenant_id, rid, identity, _correlation(request))
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)[:160] or "prescription"
    return Response(
        content=data,
        headers={
            "Content-Type": mime,
            "Content-Disposition": f'inline; filename="{safe}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/admin/prescriptions/{rid}")
async def detail(rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _verifier(request)
    return JSONResponseJS(await service.worker_detail(db, identity.tenant_id, rid, identity, _correlation(request)))


@router.post("/admin/prescriptions/{rid}/verify", status_code=201)
async def verify(rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _verifier(request)
    dto = validate_body(VerifyPrescriptionDto, await read_body(request))
    return JSONResponseJS(await service.verify(db, identity.tenant_id, rid, dto, identity, _correlation(request)), 201)


@router.post("/admin/prescriptions/{rid}/reject", status_code=201)
async def reject(rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _verifier(request)
    dto = validate_body(PrescriptionDecisionDto, await read_body(request))
    return JSONResponseJS(
        await service.reject(db, identity.tenant_id, rid, dto, identity, _correlation(request), False), 201
    )


@router.post("/admin/prescriptions/{rid}/request-clearer-image", status_code=201)
async def request_clearer_image(rid: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _verifier(request)
    dto = validate_body(PrescriptionDecisionDto, await read_body(request))
    return JSONResponseJS(
        await service.reject(db, identity.tenant_id, rid, dto, identity, _correlation(request), True), 201
    )
