"""src/schemes/scheme-admin.controller.ts and patient-scheme.controller.ts"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.db import get_db, row_json
from app.core.errors import not_found, unauthorized
from app.core.jsjson import JSONResponseJS
from app.core.security.guards import require_worker_role
from app.core.security.identity import HostIdentity, require_identity
from app.modules.auth.models import MobileUser
from app.modules.schemes import service
from app.modules.schemes.service import Scheme

router = APIRouter()


async def _worker(request: Request) -> HostIdentity:
    identity = await require_identity(request)
    require_worker_role(identity)
    return identity


@router.get("/admin/schemes")
async def admin_list(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    q = request.query_params
    rows = await service.list_schemes(db, identity.tenant_id, q.get("state"), q.get("scope"), q.get("query"))
    return JSONResponseJS([row_json(s) for s in rows])


@router.post("/admin/schemes", status_code=201)
async def admin_upsert(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    return JSONResponseJS(await service.upsert(db, identity.tenant_id, await read_body(request)), 201)


@router.get("/admin/schemes/{scheme_id}/eligibility")
async def admin_eligibility(scheme_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    return JSONResponseJS((await service.eligibility(db, identity.tenant_id, scheme_id))[1])


def _patient_view(s: Scheme) -> dict[str, Any]:
    return {
        "id": s.scheme_id,
        "name": s.name,
        "description": s.description or None,
        "geographyScope": s.geography_scope,
        "state": s.state or None,
        "eligibilityCriteria": s.eligibility_criteria or None,
        "benefitsDescription": s.benefits_description or None,
        "coverageInformation": s.coverage_information or None,
        "requiredDocuments": s.required_documents or [],
        "applicationProcess": s.application_process or None,
        "officialUrl": s.official_url or None,
        "helpline": s.helpline or None,
        "sourceVersion": s.source_version or None,
        "eligibilityStatus": "ELIGIBILITY_CHECK_REQUIRED",
    }


async def _patient(request: Request, db: AsyncSession) -> tuple[HostIdentity, MobileUser]:
    identity = await require_identity(request)
    if identity.auth_type != "MOBILE" or not identity.mobile_user_id:
        raise unauthorized("Mobile authentication is required.")
    patient = (
        await db.execute(
            select(MobileUser).where(
                MobileUser.id == uuid.UUID(identity.mobile_user_id),
                MobileUser.tenant_id == uuid.UUID(identity.tenant_id),
                MobileUser.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if patient is None:
        raise unauthorized("Mobile patient is unavailable.")
    return identity, patient


@router.get("/patient/schemes")
async def patient_list(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity, patient = await _patient(request, db)
    query = (request.query_params.get("query") or "").strip() or None
    rows = await service.list_schemes(db, identity.tenant_id, state=patient.state, query=query)
    return JSONResponseJS(
        {
            "state": patient.state,
            "eligibilityStatus": "ELIGIBILITY_CHECK_REQUIRED",
            "schemes": [_patient_view(s) for s in rows],
            "notice": "Eligibility requires official verification through the scheme authority.",
        }
    )


@router.get("/patient/schemes/{scheme_id}/eligibility")
async def patient_eligibility(scheme_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity, patient = await _patient(request, db)
    scheme, result = await service.eligibility(db, identity.tenant_id, scheme_id)
    if scheme.geography_scope == "STATE" and (scheme.state or "").lower() != patient.state.lower():
        raise not_found("SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE", code="SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE")
    return JSONResponseJS({"status": result["status"], "message": result["message"], "scheme": _patient_view(scheme)})
