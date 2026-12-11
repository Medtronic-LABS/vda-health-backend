"""Server-side prescription context for chat (Redis, 4 h). Ported from
src/prescription-context/prescription-session-context.service.ts. The whole object is never sent to Gemini.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import bad_request, forbidden, not_found
from app.core.jsjson import js_stringify
from app.core.jstext import collapse_ws, js_trim
from app.core.redis import get_redis
from app.core.security.identity import HostIdentity
from app.modules.prescriptions.models import Prescription
from app.modules.sessions.models import Session

TTL_SECONDS = 4 * 60 * 60
KEY_PREFIX = "vda:prescription-session-context:"
_PII = re.compile(
    r"(?:\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\b\d{10,16}\b|\b(?:abha|phone|mobile|email|address|pincode)\b)",
    re.I | re.A,
)
_CONTROL = re.compile("[\u0000-\u001f\u007f]")


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def normalize(value: str) -> str:
    """toLocaleLowerCase(), then drop everything but \\p{L} and \\p{N}."""
    return "".join(ch for ch in value.lower() if unicodedata.category(ch)[0] in "LN")


def clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = collapse_ws(js_trim(value))
    if not text or _utf16_len(text) > 120 or _CONTROL.search(text) or _PII.search(text):
        return None
    return text


def _required(value: Any, code: str) -> str:
    text = clean_text(value)
    if not text:
        raise bad_request(code)
    return text


def _optional(value: Any, key: str) -> dict[str, str]:
    text = None if value is None or value == "" else clean_text(value)
    if value is not None and value != "" and not text:
        raise bad_request("PRESCRIPTION_CONTEXT_UNSAFE_VALUE")
    return {key: text} if text else {}


def to_medicine(source: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": _required(source.get("normalizedName") or source.get("medicationName"), "MEDICINE_NAME_UNSAFE"),
        **_optional(source.get("strength"), "strength"),
        **_optional(source.get("frequency"), "frequency"),
        **_optional(source.get("timing"), "timingInstruction"),
        **_optional(source.get("instructions"), "administrationInstruction"),
    }


def to_investigation(source: dict[str, Any]) -> dict[str, Any]:
    return {"name": _required(source.get("normalizedName") or source.get("rawName"), "INVESTIGATION_NAME_UNSAFE")}


def to_reminders(source: list[dict[str, Any]], by_name: dict[str, str]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for reminder in source:
        name = by_name.get(normalize(reminder["medicine_name"]))
        if not name or normalize(name) in seen:
            continue
        seen.add(normalize(name))
        out.append({"medicineName": name, "reminderTimes": sorted(dict.fromkeys(reminder["reminder_times"]))})
    return out


def _key(session_id: str) -> str:
    return f"{KEY_PREFIX}{session_id}"


async def get(session_id: str) -> dict[str, Any] | None:
    stored = await get_redis().get(_key(session_id))
    if not stored:
        return None
    try:
        context = json.loads(stored)
    except ValueError:
        return None
    ok = isinstance(context, dict) and all(
        isinstance(context.get(k), list) for k in ("medicines", "reminders", "investigations")
    )
    return context if ok else None


async def _save(session_id: str, context: dict[str, Any]) -> None:
    await get_redis().set(_key(session_id), js_stringify(context), TTL_SECONDS)


async def refresh(db: AsyncSession, session_id: str, identity: HostIdentity, dto: dict[str, Any]) -> dict[str, int]:
    session = (
        await db.execute(
            select(Session).where(
                Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(identity.tenant_id)
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise not_found("SESSION_NOT_FOUND")
    if session.external_id != identity.external_id or session.status != "ACTIVE":
        raise forbidden("TENANT_ACCESS_DENIED")
    prescription = (
        await db.execute(
            select(Prescription)
            .where(
                Prescription.id == uuid.UUID(dto["prescription_id"]),
                Prescription.tenant_id == uuid.UUID(identity.tenant_id),
                Prescription.patient_ref == session.subject_abha_ref,
                Prescription.verification_status == "VERIFIED",
                Prescription.active_plan.is_(True),
                Prescription.plan_revision == dto["plan_revision"],
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if prescription is None or not prescription.verified_medications:
        raise bad_request("VERIFIED_PRESCRIPTION_REQUIRED")
    previous = await get(session_id)
    medicines = [to_medicine(m) for m in prescription.verified_medications]
    investigations = [to_investigation(i) for i in prescription.verified_investigations or []]
    by_name = {normalize(m["name"]): m["name"] for m in medicines}
    context: dict[str, Any] = {
        "medicines": medicines,
        "reminders": to_reminders(dto.get("reminders") or [], by_name),
        "investigations": investigations,
    }
    last_med = (previous or {}).get("lastReferencedMedicine")
    if last_med and normalize(last_med) in by_name:
        context["lastReferencedMedicine"] = by_name[normalize(last_med)]
    last_inv = (previous or {}).get("lastReferencedInvestigation")
    if last_inv and any(normalize(i["name"]) == normalize(last_inv) for i in investigations):
        context["lastReferencedInvestigation"] = last_inv
    if (previous or {}).get("pendingMedicationSafety") == "MISSED_DOSE":
        context["pendingMedicationSafety"] = "MISSED_DOSE"
        if previous and previous.get("pendingMedicationSafetyLanguage"):
            context["pendingMedicationSafetyLanguage"] = previous["pendingMedicationSafetyLanguage"]
    await _save(session_id, context)
    return {
        "medicineCount": len(medicines),
        "reminderCount": len(context["reminders"]),
        "investigationCount": len(investigations),
    }


async def current_verified_for_patient(
    db: AsyncSession, session_id: str, identity: HostIdentity
) -> dict[str, Any] | None:
    """Read-only fallback when the short-lived reminder context has expired."""
    session = (
        await db.execute(
            select(Session).where(
                Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(identity.tenant_id)
            )
        )
    ).scalar_one_or_none()
    if session is None or session.external_id != identity.external_id or session.status != "ACTIVE":
        return None
    prescription = (
        await db.execute(
            select(Prescription)
            .where(
                Prescription.tenant_id == uuid.UUID(identity.tenant_id),
                Prescription.patient_ref == session.subject_abha_ref,
                Prescription.verification_status == "VERIFIED",
                Prescription.active_plan.is_(True),
            )
            .order_by(Prescription.plan_revision.desc(), Prescription.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if prescription is None:
        return None
    return {
        "medicines": [to_medicine(i) for i in prescription.verified_medications or []],
        "investigations": [to_investigation(i) for i in prescription.verified_investigations or []],
        "reminders": [],
        "remindersUnavailable": True,
    }


async def set_last_referenced_medicine(session_id: str, medicine_name: str) -> None:
    context = await get(session_id)
    medicine = next(
        (m for m in (context or {}).get("medicines", []) if normalize(m["name"]) == normalize(medicine_name)), None
    )
    if not context or not medicine:
        return
    context["lastReferencedMedicine"] = medicine["name"]
    await _save(session_id, context)


async def set_last_referenced_investigation(session_id: str, name: str) -> None:
    context = await get(session_id)
    item = next((i for i in (context or {}).get("investigations", []) if normalize(i["name"]) == normalize(name)), None)
    if not context or not item:
        return
    context["lastReferencedInvestigation"] = item["name"]
    await _save(session_id, context)


async def set_pending_missed_dose(session_id: str, language: str) -> None:
    context = await get(session_id)
    if not context or not context.get("medicines"):
        return
    context["pendingMedicationSafety"] = "MISSED_DOSE"
    context["pendingMedicationSafetyLanguage"] = language
    await _save(session_id, context)


async def clear_pending_medication_safety(session_id: str) -> None:
    context = await get(session_id)
    if not context or not context.get("pendingMedicationSafety"):
        return
    context.pop("pendingMedicationSafety", None)
    context.pop("pendingMedicationSafetyLanguage", None)
    await _save(session_id, context)
