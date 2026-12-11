"""Demo patients used by the admin portal. Ported from src/dev/dev-demo.controller.ts (all routes need AuthGuard)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import bad_request, forbidden, not_found
from app.core.jsjson import UNDEFINED, JSONResponseJS, js_iso
from app.core.security.identity import HostIdentity, require_identity
from app.modules.auth.models import Tenant
from app.modules.consent.service import create_consent
from app.modules.patients import service
from app.modules.sessions.service import create_session, get_session

router = APIRouter(prefix="/dev/demo")


def _assert_enabled() -> None:
    if not get_settings().dev_auth_enabled:
        raise bad_request("Development demo is disabled.")


async def _ensure_tenant(db: AsyncSession, tenant_id: str) -> None:
    tid = uuid.UUID(tenant_id)
    if (await db.execute(select(Tenant.id).where(Tenant.id == tid))).first():
        return
    db.add(Tenant(id=tid, name="VDA Development Demo", domain="dev.vda.local", status="ACTIVE"))
    await db.commit()


async def _identity(request: Request) -> HostIdentity:
    identity = await require_identity(request)
    _assert_enabled()
    return identity


@router.post("/session", status_code=201)
async def demo_session(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    if not identity.subject_abha_ref:
        raise bad_request("Development subject identity is unavailable.")
    await _ensure_tenant(db, identity.tenant_id)
    consent = await create_consent(
        db, identity.tenant_id, identity.external_id, "development-demo-v1", "hi", {"mode": "development-demo"}
    )
    session = await create_session(
        db,
        {
            "external_id": identity.external_id,
            "subject_abha_ref": identity.subject_abha_ref,
            "speaker": "self",
            "locale_hint": "hi",
            "consent_artefact_id": str(consent.id),
        },
        identity,
        request.state.correlation_id,
    )
    return JSONResponseJS(
        {
            "session_id": str(session.id),
            "expires_at": js_iso(session.absolute_expires_at),
            "context_loaded": True,
            "development_demo": True,
        },
        status_code=201,
    )


@router.get("/patients")
async def list_patients(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    return JSONResponseJS([p.to_json() for p in await service.list_patients(db, identity.tenant_id)])


@router.get("/patient-selection")
async def patient_selection(request: Request) -> JSONResponseJS:
    await _identity(request)
    return JSONResponseJS(service.file_patients())


@router.post("/patient-selection/{patient_id}/session", status_code=201)
async def selection_session(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    patient = service.file_patient(patient_id)
    if not patient or patient.get("source") != "local-file":
        raise not_found("LOCAL_PATIENT_NOT_FOUND")
    await _ensure_tenant(db, identity.tenant_id)
    language = patient.get("language") or "en"
    consent = await create_consent(
        db,
        identity.tenant_id,
        identity.external_id,
        "local-prototype-patient-v1",
        language,
        {"mode": "local-prototype-patient"},
    )
    session = await create_session(
        db,
        {
            "external_id": identity.external_id,
            "subject_abha_ref": f"local-file:{patient['id']}",
            "speaker": "self",
            "locale_hint": language,
            "consent_artefact_id": str(consent.id),
        },
        identity,
        request.state.correlation_id,
    )
    return JSONResponseJS(
        {
            "session_id": str(session.id),
            "locale": language,
            "development_demo": True,
            "patient_data_source": "local-file",
        },
        status_code=201,
    )


@router.post("/patients", status_code=201)
async def create_patient(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    body = await read_body(request)
    body = body if isinstance(body, dict) else {}
    if not all(body.get(k) for k in ("name", "age", "gender", "state", "district")):
        raise bad_request("name, age, gender, state and district are required for a synthetic patient.")
    return JSONResponseJS(await service.create_patient(db, identity.tenant_id, body), status_code=201)


@router.get("/patients/{patient_id}")
async def get_patient(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    return JSONResponseJS((await service.get_patient(db, identity.tenant_id, patient_id)).to_json())


@router.patch("/patients/{patient_id}")
async def update_patient(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    body = await read_body(request)
    return JSONResponseJS(
        await service.update_patient(db, identity.tenant_id, patient_id, body if isinstance(body, dict) else {})
    )


@router.delete("/patients/{patient_id}")
async def delete_patient(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    await service.remove_patient(db, identity.tenant_id, patient_id)
    return JSONResponseJS({"deleted": True})


@router.post("/patients/{patient_id}/session", status_code=201)
async def patient_session(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    patient = await service.get_patient(db, identity.tenant_id, patient_id)
    await _ensure_tenant(db, identity.tenant_id)
    consent = await create_consent(
        db,
        identity.tenant_id,
        identity.external_id,
        "synthetic-development-v1",
        patient.language,
        {"mode": "synthetic-development", "syntheticPatientId": patient.synthetic_patient_id},
    )
    session = await create_session(
        db,
        {
            "external_id": identity.external_id,
            "subject_abha_ref": f"synthetic:{patient.synthetic_patient_id}",
            "speaker": "self",
            "locale_hint": patient.language,
            "consent_artefact_id": str(consent.id),
        },
        identity,
        request.state.correlation_id,
    )
    return JSONResponseJS(
        {
            "session_id": str(session.id),
            "synthetic_patient_id": str(patient.id),
            "patient_name": patient.name,
            "locale": patient.language,
            "development_demo": True,
        },
        status_code=201,
    )


def _pick(item: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    """{ name: item.name, dosage: item.dosage, ... } — absent properties are undefined and drop out of the JSON."""
    item = item if isinstance(item, dict) else {}
    return {k: item.get(k, UNDEFINED) for k in keys}


@router.get("/sessions/{session_id}/patient-context")
async def patient_context(session_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    session = await get_session(db, session_id)
    if session is None:
        raise not_found("SESSION_NOT_FOUND")
    if str(session.tenant_id) != identity.tenant_id:
        raise forbidden("TENANT_ACCESS_DENIED")
    patient = await service.patient_by_reference(db, identity.tenant_id, session.subject_abha_ref)
    if not patient:
        raise not_found("PATIENT_CONTEXT_NOT_FOUND", code="PATIENT_CONTEXT_NOT_FOUND")
    profile = patient["clinicalProfile"]
    return JSONResponseJS(
        {
            "development_demo": True,
            "patient": {
                "name": patient["name"],
                "age": patient.get("age", UNDEFINED),
                "gender": patient.get("gender", UNDEFINED),
                "language": patient.get("language", UNDEFINED),
                "dataSource": patient["source"],
                "conditions": [
                    d["name"] for d in profile["diagnoses"] if isinstance(d, dict) and isinstance(d.get("name"), str)
                ],
                "medications": [
                    _pick(m, ("name", "dosage", "frequency"))
                    for m in profile["medications"]
                    if isinstance(m, dict) and isinstance(m.get("name"), str)
                ],
                "labs": [
                    _pick(m, ("name", "value", "unit"))
                    for m in profile["labResults"]
                    if isinstance(m, dict) and isinstance(m.get("name"), str)
                ],
            },
        }
    )


@router.post("/feedback", status_code=201)
async def feedback(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _identity(request)
    body = await read_body(request)
    await service.record_feedback(db, identity.tenant_id, body if isinstance(body, dict) else {})
    return JSONResponseJS({"recorded": True}, status_code=201)
