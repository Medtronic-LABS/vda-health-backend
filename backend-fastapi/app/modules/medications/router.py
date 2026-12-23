"""src/medications/medication.controller.ts — @Controller('dev/demo/patients/:patientId/medications'), AuthGuard.

`adherence/events` is registered before `/{medication_id}/...` routes (static segments first).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.config import get_settings
from app.core.db import get_db, row_json
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import require_identity
from app.modules.medications import service
from app.modules.patients.service import get_patient

router = APIRouter()
BASE = "/dev/demo/patients/{patient_id}/medications"


async def _ref(db: AsyncSession, tenant_id: str, patient_id: str) -> str:
    patient = await get_patient(db, tenant_id, patient_id)
    return f"synthetic:{patient.synthetic_patient_id}"


@router.get(BASE)
async def list_medications(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    rows = await service.list_medications(db, identity.tenant_id, await _ref(db, identity.tenant_id, patient_id))
    return JSONResponseJS([row_json(m) for m in rows])


@router.get(BASE + "/adherence/events")
async def events(patient_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    rows = await service.list_adherence(db, identity.tenant_id, await _ref(db, identity.tenant_id, patient_id))
    return JSONResponseJS([row_json(e) for e in rows])


@router.post(BASE + "/{medication_id}/confirm", status_code=201)
async def confirm(
    patient_id: str, medication_id: str, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponseJS:
    identity = await require_identity(request)
    correlation_id = getattr(request.state, "correlation_id", None) or "medication-confirm"
    return JSONResponseJS(row_json(await service.confirm(db, identity.tenant_id, medication_id, correlation_id)), 201)


@router.post(BASE + "/{medication_id}/adherence", status_code=201)
async def record(
    patient_id: str, medication_id: str, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponseJS:
    identity = await require_identity(request)
    raw = await read_body(request)
    body: dict[str, Any] = raw if isinstance(raw, dict) else {}
    patient_ref = await _ref(db, identity.tenant_id, patient_id)
    event = await service.record_adherence(
        db,
        tenant_id=identity.tenant_id,
        medication_id=medication_id,
        patient_ref=patient_ref,
        scheduled_date=body.get("scheduledDate"),
        schedule_slot=body.get("scheduleSlot") or None,
        status=body.get("status"),
        source="PATIENT",
        notes=body.get("notes") or None,
    )
    return JSONResponseJS(event, 201)


@router.get(BASE + "/{medication_id}/adherence/prompt-eligibility/{scheduled_date}/{schedule_slot}")
async def prompt_eligibility(
    patient_id: str,
    medication_id: str,
    scheduled_date: str,
    schedule_slot: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> JSONResponseJS:
    identity = await require_identity(request)
    cooldown = get_settings().medication_adherence_cooldown_minutes
    already = await service.has_recent_schedule_event(
        db,
        identity.tenant_id,
        medication_id,
        scheduled_date,
        None if schedule_slot == "none" else schedule_slot,
        cooldown,
    )
    return JSONResponseJS(
        {
            "eligible": not already,
            "cooldownMinutes": cooldown,
            "reason": "SCHEDULE_CONTEXT_ALREADY_CONFIRMED_WITHIN_COOLDOWN"
            if already
            else "NO_RECENT_SCHEDULE_CONTEXT_CONFIRMATION",
        }
    )
