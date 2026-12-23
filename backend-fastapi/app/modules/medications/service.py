"""Medications and adherence. Ported from src/medications/medication.service.ts.

handleConversation() (the chat-side medication flow) is ported with the chat orchestrator in group 6, where its
behaviour is exercised; everything the REST endpoints and the prescription flow use is here.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Date, String, cast, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import sessionmaker
from app.core.errors import bad_request, not_found
from app.core.jsjson import js_iso
from app.modules.audit.service import log_event
from app.modules.medications.models import Medication, MedicationAdherenceEvent


def _now_ms() -> datetime:
    """new Date(): millisecond precision."""
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _pg_param(value: Any) -> str | None:
    """How node-postgres sends a JS value as a query parameter (prepareValue): strings as-is, objects as JSON,
    everything else through String()."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _pg_date(value: Any) -> Any:
    """A date bound the way TypeORM binds a string to a `date` column: Postgres parses it (and rejects bad input)."""
    return cast(literal(_pg_param(value), String), Date)


async def create_candidates(
    db: AsyncSession, tenant_id: str, patient_ref: str, prescription_id: str, items: list[dict[str, Any]]
) -> list[Medication]:
    out = []
    for item in items:
        if not item.get("medicationName"):
            continue
        name = str(item["medicationName"]).strip()
        med = Medication(
            tenant_id=uuid.UUID(tenant_id),
            patient_ref=patient_ref,
            source_prescription_id=prescription_id,
            name=name,
            normalized_name=name.lower(),
            strength=item.get("strength") or None,
            dosage=item.get("dosage") or None,
            frequency=item.get("frequency") or None,
            route=item.get("route") or None,
            timing=item.get("timing") or None,
            duration=item.get("duration") or None,
            instructions=item.get("instructions") or None,
            status="INACTIVE",
            verification_status="VALIDATION_REQUIRED",
            source_type="PRESCRIPTION",
            source_reference=prescription_id,
        )
        db.add(med)
        out.append(med)
    await db.commit()
    for med in out:
        await db.refresh(med)
    return out


async def list_medications(db: AsyncSession, tenant_id: str, patient_ref: str | None = None) -> list[Medication]:
    q = select(Medication).where(Medication.tenant_id == uuid.UUID(tenant_id))
    if patient_ref:
        q = q.where(Medication.patient_ref == patient_ref)
    return list((await db.execute(q.order_by(Medication.created_at.desc()))).scalars())


async def active_for_patient(db: AsyncSession, tenant_id: str, patient_ref: str) -> list[Medication]:
    q = select(Medication).where(
        Medication.tenant_id == uuid.UUID(tenant_id),
        Medication.patient_ref == patient_ref,
        Medication.verification_status == "CONFIRMED",
        Medication.status == "ACTIVE",
    )
    return list((await db.execute(q.order_by(Medication.created_at.desc()))).scalars())


async def _audit(**kwargs: Any) -> None:
    # The old service logs through AuditService's own repository, outside the confirm transaction.
    async with sessionmaker()() as audit_db:
        await log_event(audit_db, **kwargs)


async def confirm(
    db: AsyncSession, tenant_id: str, medication_id: str, correlation_id: str | None = None
) -> Medication:
    corr_id = correlation_id or "medication-confirm"
    tid = uuid.UUID(tenant_id)
    medication = (
        await db.execute(
            select(Medication).where(Medication.id == uuid.UUID(medication_id), Medication.tenant_id == tid)
        )
    ).scalar_one_or_none()
    if medication is None:
        raise not_found("MEDICATION_NOT_FOUND", code="MEDICATION_NOT_FOUND")
    if medication.verification_status == "REJECTED" or medication.status == "REJECTED":
        raise bad_request("REJECTED_MEDICATION_REQUIRES_NEW_EXPLICIT_CONFIRMATION_FLOW")
    if medication.verification_status not in ("VALIDATION_REQUIRED", "CONFIRMED"):
        raise bad_request("INVALID_MEDICATION_CONFIRMATION_TRANSITION")

    existing = (
        await db.execute(
            select(Medication)
            .where(
                Medication.tenant_id == tid,
                Medication.patient_ref == medication.patient_ref,
                Medication.normalized_name == (medication.normalized_name or medication.name.strip().lower()),
                Medication.status == "ACTIVE",
                Medication.verification_status == "CONFIRMED",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    common = {
        "tenant_id": tenant_id,
        "subject_abha_ref": medication.patient_ref,
        "acting_principal": "medication-service",
        "correlation_id": corr_id,
        "entity_name": "medication",
        "entity_id": str(medication.id),
    }
    if existing is not None and existing.id != medication.id:
        existing.status = "INACTIVE"
        await db.flush()
        await _audit(
            **common,
            action="medication_dose_changed",
            details={
                "medicationName": medication.name,
                "current": {
                    "medicationId": str(existing.id),
                    "strength": existing.strength,
                    "dosage": existing.dosage,
                    "frequency": existing.frequency,
                    "status": "INACTIVE",
                },
                "new": {
                    "medicationId": str(medication.id),
                    "strength": medication.strength,
                    "dosage": medication.dosage,
                    "frequency": medication.frequency,
                    "status": "ACTIVE",
                },
            },
        )
    else:
        await _audit(
            **common,
            action="medication_confirmed",
            details={
                "medicationName": medication.name,
                "strength": medication.strength,
                "dosage": medication.dosage,
                "frequency": medication.frequency,
            },
        )
    medication.verification_status = "CONFIRMED"
    medication.status = "ACTIVE"
    await db.commit()
    await db.refresh(medication)
    return medication


async def confirm_prescription(db: AsyncSession, tenant_id: str, prescription_id: str) -> list[Medication]:
    candidates = (
        await db.execute(
            select(Medication.id).where(
                Medication.tenant_id == uuid.UUID(tenant_id), Medication.source_prescription_id == prescription_id
            )
        )
    ).scalars()
    return [await confirm(db, tenant_id, str(mid)) for mid in list(candidates)]


async def record_adherence(
    db: AsyncSession,
    *,
    tenant_id: str,
    medication_id: str,
    patient_ref: str,
    scheduled_date: Any,
    schedule_slot: Any,
    status: Any,
    source: str,
    notes: Any = None,
) -> dict[str, Any]:
    """Returns the saved entity as TypeORM does: create() fills columns in entity order, save() appends id and
    createdAt. The request values are echoed as sent (the body is untyped in the old controller)."""
    medication = (
        await db.execute(
            select(Medication.id).where(
                Medication.id == uuid.UUID(medication_id),
                Medication.tenant_id == uuid.UUID(tenant_id),
                Medication.patient_ref == patient_ref,
                Medication.verification_status == "CONFIRMED",
                Medication.status == "ACTIVE",
            )
        )
    ).first()
    if medication is None:
        raise bad_request("ADHERENCE_REQUIRES_CONFIRMED_ACTIVE_MEDICATION")
    slot, note = schedule_slot or None, notes or None
    confirmed_at = _now_ms()
    row = (
        await db.execute(
            insert(MedicationAdherenceEvent)
            .values(
                tenant_id=uuid.UUID(tenant_id),
                medication_id=uuid.UUID(medication_id),
                patient_ref=patient_ref,
                scheduled_date=_pg_date(scheduled_date) if scheduled_date is not None else None,
                schedule_slot=_pg_param(slot),
                status=_pg_param(status),
                confirmed_at=confirmed_at,
                source=source,
                notes=_pg_param(note),
            )
            .returning(MedicationAdherenceEvent.id, MedicationAdherenceEvent.created_at)
        )
    ).one()
    await db.commit()
    out: dict[str, Any] = {
        "tenantId": tenant_id,
        "medicationId": medication_id,
        "patientRef": patient_ref,
        "scheduledDate": scheduled_date,
        "scheduleSlot": slot,
        "status": status,
        "confirmedAt": js_iso(confirmed_at),
        "source": source,
        "notes": note,
        "id": str(row[0]),
        "createdAt": js_iso(row[1]),
    }
    if scheduled_date is None:  # undefined properties are dropped by JSON.stringify
        del out["scheduledDate"]
    if status is None:
        del out["status"]
    return out


async def list_adherence(
    db: AsyncSession, tenant_id: str, patient_ref: str | None = None
) -> list[MedicationAdherenceEvent]:
    q = select(MedicationAdherenceEvent).where(MedicationAdherenceEvent.tenant_id == uuid.UUID(tenant_id))
    if patient_ref:
        q = q.where(MedicationAdherenceEvent.patient_ref == patient_ref)
    return list((await db.execute(q.order_by(MedicationAdherenceEvent.confirmed_at.desc()))).scalars())


async def has_recent_schedule_event(
    db: AsyncSession,
    tenant_id: str,
    medication_id: str,
    scheduled_date: str,
    schedule_slot: str | None,
    cooldown_minutes: int,
) -> bool:
    e = MedicationAdherenceEvent
    q = select(e.id).where(
        e.tenant_id == uuid.UUID(tenant_id),
        e.medication_id == uuid.UUID(medication_id),
        e.scheduled_date == _pg_date(scheduled_date),
        e.schedule_slot == schedule_slot if schedule_slot else e.schedule_slot.is_(None),
        e.confirmed_at >= _now_ms() - timedelta(minutes=cooldown_minutes),
    )
    return (await db.execute(q.limit(1))).first() is not None
