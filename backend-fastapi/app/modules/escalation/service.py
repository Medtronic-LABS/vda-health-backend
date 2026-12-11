"""EscalationService: clinician review of SafetyGate escalations and the patient's delayed teleconsultation fallback.
Ported from src/escalation/escalation.service.ts. `createFromSafety` is never called on the live branch (known-quirks
Q5), so escalations only exist when inserted directly.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import row_json
from app.core.errors import bad_request, forbidden, not_found
from app.core.jsjson import js_iso
from app.core.jsregex import js_test
from app.core.jstext import js_trim, locale_key
from app.core.security.identity import HostIdentity
from app.modules.audit.service import log_event
from app.modules.chat.models import ConversationTurn
from app.modules.escalation.models import ClinicalEscalation
from app.modules.facilities.search import FacilitySearch, search_with_schemes
from app.modules.patients.service import patient_by_reference
from app.modules.sessions.models import Session

_UNSUITED = r"\b(eye|ophthalm|optom|orthop|dental|dentist|dermat|skin|physio|physiotherap|fertility|ivf)\b"
_LEVEL_RANK = {"DH": 0, "SDH": 1, "CHC": 2, "HWC_PHC": 4, "HWC_SHC": 4}


def _overlay(result: dict[str, Any], attr: str) -> Any:
    overlay = result.get("iphsOverlay")
    return getattr(overlay, attr, None) if overlay is not None else None


def _capable(result: dict[str, Any]) -> bool:
    return (
        result["facility"].emergency_available is True
        or _overlay(result, "emergency_capability") == "SOURCE_REPORTED_CAPABLE"
    )


def _level_rank(result: dict[str, Any]) -> int:
    return _LEVEL_RANK.get(_overlay(result, "iphs_level") or "", 3)


def _government_rank(result: dict[str, Any]) -> int:
    if js_test(r"\b(government|govt|public|goi)\b", "", (result["facility"].hospital_type or "").lower()):
        return 0
    # A source-classified DH/SDH/CHC is higher-level public infrastructure for this emergency-only ordering.
    return 1 if _level_rank(result) <= 2 else 2


def _facility_text(result: dict[str, Any]) -> str:
    f = result["facility"]
    parts = [f.name, f.hospital_type, *(f.speciality_codes or []), *(f.supported_services or [])]
    return " ".join(p for p in parts if p).lower()


async def emergency_facilities_for_session(db: AsyncSession, tenant_id: str, session_id: str) -> list[dict[str, Any]]:
    """emergencyFacilitiesForSession(tenantId, sessionId): an escalation-only candidate pool and ranking."""
    session = (
        await db.execute(
            select(Session).where(Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(tenant_id))
        )
    ).scalar_one_or_none()
    if not session:
        return []
    patient = await patient_by_reference(db, tenant_id, session.subject_abha_ref)
    if not (patient or {}).get("state") and not (patient or {}).get("district"):
        return []
    assert patient is not None
    results = await search_with_schemes(
        db,
        tenant_id,
        FacilitySearch(state=patient.get("state"), district=patient.get("district"), emergency=True, limit=50),
    )
    inf = float("inf")
    candidates = sorted(
        (r for r in results if not js_test(_UNSUITED, "", _facility_text(r))),
        key=lambda r: (
            -int(_capable(r)),
            _government_rank(r),
            _level_rank(r),
            r["distanceKm"] if r.get("distanceKm") is not None else inf,
            locale_key(r["facility"].name),
        ),
    )[:12]
    return [
        {
            "name": r["facility"].name,
            "state": r["facility"].state or None,
            "district": r["facility"].district or None,
            "city": r["facility"].city or None,
            "address": r["facility"].address or None,
            "contactNumber": r["facility"].contact_number or None,
            "hospitalType": r["facility"].hospital_type or None,
            "schemes": r["schemes"],
            "emergencyCapabilityVerified": _capable(r),
            "distanceKm": r["distanceKm"],
            "travelTimeMinutes": r["travelTimeMinutes"],
        }
        for r in candidates
    ]


# ---- clinician review --------------------------------------------------------------------------------------

CLINICIAN_RESPONSE_WINDOW_MS = 30_000
_CONTEXT_KEYS = (
    "summary", "reason", "escalation_id", "assigned_role", "cards", "facility_results", "actions",
    "emergency_capability_note",
)  # fmt: skip


def _now() -> datetime:
    """new Date() (millisecond precision)"""
    d = datetime.now(UTC)
    return d.replace(microsecond=d.microsecond // 1000 * 1000)


def _where(value: Any, name: str) -> Any:
    """TypeORM 1.x find/update criteria throw on null/undefined values (invalidWhereValuesBehavior defaults to
    "throw"), which the global filter turns into a 500. Escalations inserted without a sessionId hit this."""
    if value is None:
        raise TypeError(f"Invalid where value for {name}: null")
    return value


def _response_context(content: dict[str, Any]) -> dict[str, Any]:
    return {k: content[k] for k in _CONTEXT_KEYS if k in content}


def _stored_response_context(output_text: str | None) -> dict[str, Any] | None:
    if not output_text:
        return None
    import json

    try:
        parsed = json.loads(output_text)
    except ValueError:
        return None
    return _response_context(parsed) if isinstance(parsed, dict) else None


async def _audit(db: AsyncSession, **kwargs: Any) -> None:
    await log_event(db, **kwargs)


async def _conversation(db: AsyncSession, escalation: ClinicalEscalation) -> list[dict[str, Any]]:
    turns = (
        await db.execute(
            select(ConversationTurn)
            .where(
                ConversationTurn.clinical_escalation_id == escalation.id,
                ConversationTurn.conversation_retention_granted.is_(True),
            )
            .order_by(ConversationTurn.turn_number.asc())
        )
    ).scalars()
    out = []
    for turn in turns:
        text = js_trim(turn.input_text) if turn.input_text is not None else None
        if not text:
            continue
        out.append(
            {
                "speaker": "CLINICIAN" if turn.speaker == "CLINICIAN" else "PATIENT",
                "text": text,
                "createdAt": turn.created_at,
            }
        )
    return out


def _messages_json(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**m, "createdAt": js_iso(m["createdAt"])} for m in messages]


async def _find_scoped(db: AsyncSession, tenant_id: str, escalation_id: str) -> ClinicalEscalation:
    # A non-UUID id fails inside Postgres in the old code (500); uuid.UUID raises the same way here.
    row = (
        await db.execute(
            select(ClinicalEscalation).where(
                ClinicalEscalation.id == uuid.UUID(escalation_id),
                ClinicalEscalation.tenant_id == uuid.UUID(tenant_id),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found("CLINICAL_ESCALATION_NOT_FOUND")
    return row


async def get(db: AsyncSession, tenant_id: str, escalation_id: str) -> dict[str, Any]:
    """get(): the entity plus its clinicalConversation (Object.assign)."""
    escalation = await _find_scoped(db, tenant_id, escalation_id)
    return {**row_json(escalation), "clinicalConversation": _messages_json(await _conversation(db, escalation))}


async def list_escalations(
    db: AsyncSession, tenant_id: str, status: str | None, tier: str | None, rule_id: str | None
) -> list[dict[str, Any]]:
    q = select(ClinicalEscalation).where(ClinicalEscalation.tenant_id == uuid.UUID(tenant_id))
    if status:
        q = q.where(ClinicalEscalation.status == status)
    # An ended clinician chat is no longer actionable; it stays under All/history.
    if status == "OPEN":
        q = q.where(ClinicalEscalation.clinical_conversation_closed_at.is_(None))
    if tier:
        q = q.where(ClinicalEscalation.tier == tier)
    if rule_id:
        q = q.where(ClinicalEscalation.rule_id == rule_id)
    rows = (await db.execute(q.order_by(ClinicalEscalation.created_at.desc()).limit(100))).scalars()
    return [row_json(r) for r in rows]


async def open_count(db: AsyncSession, tenant_id: str) -> dict[str, int]:
    count = (
        await db.execute(
            select(func.count())
            .select_from(ClinicalEscalation)
            .where(
                ClinicalEscalation.tenant_id == uuid.UUID(tenant_id),
                ClinicalEscalation.status == "OPEN",
                ClinicalEscalation.clinical_conversation_closed_at.is_(None),
            )
        )
    ).scalar_one()
    return {"open": int(count)}


async def send_clinician_message(
    db: AsyncSession,
    tenant_id: str,
    escalation_id: str,
    acting_principal: str,
    message: str,
    correlation_id: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    escalation = await _find_scoped(db, tenant_id, escalation_id)  # this.get(): its conversation is not used
    if escalation.status != "OPEN" or escalation.clinical_conversation_closed_at:
        raise bad_request("CLINICAL_CONVERSATION_NOT_OPEN")
    if idempotency_key:
        existing = (
            await db.execute(
                select(ConversationTurn).where(
                    ConversationTurn.clinical_escalation_id == escalation.id,
                    ConversationTurn.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None and existing.input_text:
            return {"speaker": "CLINICIAN", "text": existing.input_text, "createdAt": js_iso(existing.created_at)}
    session_id = _where(escalation.session_id, "sessionId")
    initial = (
        await db.execute(
            select(ConversationTurn).where(
                ConversationTurn.id == escalation.turn_id, ConversationTurn.session_id == session_id
            )
        )
    ).scalar_one_or_none()
    if initial is None:
        raise not_found("ESCALATION_CONVERSATION_NOT_FOUND")
    last = (
        await db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(ConversationTurn.turn_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    text = js_trim(message)
    turn = ConversationTurn(
        session_id=session_id,
        clinical_escalation_id=escalation.id,
        turn_number=(last.turn_number if last else 0) + 1,
        correlation_id=correlation_id,
        speaker="CLINICIAN",
        subject_ref=initial.subject_ref,
        input_text=text if initial.conversation_retention_granted else None,
        output_text=None,
        response_type="clinical-review-message",
        intent="clinical-review-message",
        selected_agent="clinician",
        latency=0,
        safety_status="CLINICAL_REVIEW",
        status="COMPLETED",
        idempotency_key=idempotency_key or None,
        conversation_retention_granted=initial.conversation_retention_granted,
    )
    db.add(turn)
    await db.commit()
    await db.refresh(turn)
    await _audit(
        db,
        tenant_id=tenant_id,
        subject_abha_ref=turn.subject_ref,
        speaker="CLINICIAN",
        acting_principal=acting_principal,
        correlation_id=correlation_id,
        action="CLINICIAN_MESSAGE_SENT",
        entity_name="clinical_escalation",
        entity_id=str(escalation.id),
        details={"session_id": str(session_id), "turn_id": str(turn.id)},
    )
    return {"speaker": "CLINICIAN", "text": text, "createdAt": js_iso(turn.created_at)}


async def _mark(db: AsyncSession, criteria: list[Any], values: dict[str, Any]) -> int:
    """Repository.update(criteria, values) -> affected rows (also bumps @UpdateDateColumn)."""
    result = await db.execute(update(ClinicalEscalation).where(*criteria).values(**values, updated_at=func.now()))
    await db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def end_clinical_conversation(
    db: AsyncSession, tenant_id: str, escalation_id: str, acting_principal: str
) -> dict[str, Any]:
    escalation = await _find_scoped(db, tenant_id, escalation_id)
    if escalation.clinical_conversation_closed_at:
        return await get(db, tenant_id, escalation_id)
    if escalation.status != "OPEN":
        raise bad_request("CLINICAL_ESCALATION_NOT_OPEN")
    affected = await _mark(
        db,
        [
            ClinicalEscalation.id == escalation.id,
            ClinicalEscalation.tenant_id == uuid.UUID(tenant_id),
            ClinicalEscalation.status == "OPEN",
            ClinicalEscalation.clinical_conversation_closed_at.is_(None),
        ],
        {"clinical_conversation_closed_at": _now(), "clinical_conversation_closed_by": acting_principal},
    )
    if affected:
        await _audit(
            db,
            tenant_id=tenant_id,
            subject_abha_ref=f"escalation:{escalation.subject_ref_hash}",
            acting_principal=acting_principal,
            correlation_id=escalation.correlation_id,
            action="CLINICAL_CHAT_ENDED",
            entity_name="clinical_escalation",
            entity_id=str(escalation.id),
            details={"session_id": str(escalation.session_id) if escalation.session_id else None},
        )
    await db.refresh(escalation)
    return await get(db, tenant_id, escalation_id)


async def review(
    db: AsyncSession, tenant_id: str, escalation_id: str, reviewer: HostIdentity, outcome: str, note: str | None
) -> dict[str, Any]:
    escalation = await _find_scoped(db, tenant_id, escalation_id)
    reviewed_at = _now()
    # Safety classification and the clinician-chat lifecycle are independent: the case stays OPEN.
    escalation.review_outcome = outcome
    escalation.reviewer_id = reviewer.external_id
    escalation.reviewer_note = (js_trim(note) if note is not None else None) or None
    escalation.reviewed_at = reviewed_at
    escalation.review_history = [
        *(escalation.review_history or []),
        {
            "action": "SAFETY_CLASSIFIED",
            "outcome": outcome,
            "reviewerId": reviewer.external_id,
            "reviewedAt": js_iso(reviewed_at),
        },
    ]
    await db.commit()
    await db.refresh(escalation)
    await _audit(
        db,
        tenant_id=tenant_id,
        subject_abha_ref=f"escalation:{escalation.subject_ref_hash}",
        acting_principal=reviewer.external_id,
        correlation_id=escalation.correlation_id,
        action="clinical_escalation_reviewed",
        entity_name="clinical_escalation",
        entity_id=str(escalation.id),
        details={
            "outcome": outcome,
            "status": escalation.status,
            "rule_id": escalation.rule_id,
            "tier": escalation.tier,
        },
    )
    return row_json(escalation)


async def review_response(
    db: AsyncSession,
    tenant_id: str,
    escalation_id: str,
    reviewer: HostIdentity,
    decision: str,
    note: str | None,
    corrected_response: str | None,
) -> dict[str, Any]:
    import json

    escalation = await _find_scoped(db, tenant_id, escalation_id)
    original = escalation.original_patient_response or escalation.patient_safe_response or None
    correction = js_trim(corrected_response) if corrected_response is not None else None
    if decision == "CORRECTED" and not correction:
        raise bad_request("CORRECTED_RESPONSE_REQUIRED")
    reviewed_at = _now()
    escalation.original_patient_response = original
    escalation.response_review_decision = decision
    escalation.corrected_patient_response = correction if decision == "CORRECTED" else None
    escalation.response_reviewer_id = reviewer.external_id
    escalation.response_reviewed_at = reviewed_at
    entry: dict[str, Any] = {
        "action": decision,
        "reviewerId": reviewer.external_id,
        "reviewedAt": js_iso(reviewed_at),
        "originalResponse": original,
    }
    if decision == "CORRECTED":  # `undefined` keys are dropped by JSON.stringify
        entry["correctedResponse"] = correction
    trimmed_note = js_trim(note) if note is not None else None
    if trimmed_note:
        entry["note"] = trimmed_note
    escalation.review_history = [*(escalation.review_history or []), entry]
    if decision == "CORRECTED":
        try:
            session_id = _where(escalation.session_id, "sessionId")
            turn = (
                await db.execute(
                    select(ConversationTurn).where(
                        ConversationTurn.id == escalation.turn_id, ConversationTurn.session_id == session_id
                    )
                )
            ).scalar_one_or_none()
            if not escalation.original_response_context:
                escalation.original_response_context = _stored_response_context(turn.output_text if turn else None)
            corrected = (
                {**escalation.original_response_context, "summary": correction, "reason": correction}
                if escalation.original_response_context
                else None
            )
            if turn is not None and turn.output_text and corrected:
                # Keep source-backed facility cards and every other existing structured component.
                turn.output_text = json.dumps(corrected, ensure_ascii=False, separators=(",", ":"))
            await db.commit()
        except Exception:
            await db.rollback()  # the old transaction rolls back
            raise
    else:
        await db.commit()
    await db.refresh(escalation)
    action = {
        "APPROVED": "clinical_response_approved",
        "CORRECTED": "clinical_response_corrected",
    }.get(decision, "clinical_response_annotated")
    await _audit(
        db,
        tenant_id=tenant_id,
        subject_abha_ref=f"escalation:{escalation.subject_ref_hash}",
        acting_principal=reviewer.external_id,
        correlation_id=escalation.correlation_id,
        action=action,
        entity_name="clinical_escalation",
        entity_id=str(escalation.id),
        details={
            "decision": decision,
            "rule_id": escalation.rule_id,
            "tier": escalation.tier,
            "patient_delivery_configured": False,
        },
    )
    return row_json(escalation)


# ---- patient fallback ----------------------------------------------------------------------------------------

_NO_REVIEW: dict[str, Any] = {
    "reviewRequested": False,
    "teleconsultationOffered": False,
    "teleconsultationConfigured": False,
    "clinicalChatState": "ENDED",
    "clinicianResponseDeadline": None,
    "firstClinicianResponseAt": None,
    "fallbackShownAt": None,
    "nearbyFacilities": [],
}


async def _latest(db: AsyncSession, tenant_id: str, session_id: str, *, open_only: bool) -> ClinicalEscalation | None:
    q = select(ClinicalEscalation).where(
        ClinicalEscalation.tenant_id == uuid.UUID(tenant_id), ClinicalEscalation.session_id == uuid.UUID(session_id)
    )
    if open_only:
        q = q.where(ClinicalEscalation.status == "OPEN", ClinicalEscalation.clinical_conversation_closed_at.is_(None))
    return (await db.execute(q.order_by(ClinicalEscalation.created_at.desc()).limit(1))).scalar_one_or_none()


async def patient_fallback_state(
    db: AsyncSession, tenant_id: str, session_id: str, external_id: str | None
) -> dict[str, Any]:
    """The browser may poll; the server alone decides eligibility from the persisted escalation timestamp."""
    if external_id:
        session = (
            await db.execute(
                select(Session).where(Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(tenant_id))
            )
        ).scalar_one_or_none()
        if session is None:
            raise not_found("SESSION_NOT_FOUND")
        if session.external_id != external_id:
            raise forbidden("TENANT_ACCESS_DENIED")
    escalation = await _latest(db, tenant_id, session_id, open_only=False)
    if escalation is None:
        return {**_NO_REVIEW, "messages": []}
    messages = await _conversation(db, escalation)
    if escalation.status != "OPEN" or escalation.clinical_conversation_closed_at:
        return {**_NO_REVIEW, "messages": _messages_json(messages)}
    first = next((m["createdAt"] for m in messages if m["speaker"] == "CLINICIAN"), None)
    responded = first is not None
    deadline = escalation.created_at + timedelta(milliseconds=CLINICIAN_RESPONSE_WINDOW_MS)
    eligible = _now() >= deadline
    if eligible and not responded and not escalation.teleconsultation_offered_at:
        affected = await _mark(
            db,
            [
                ClinicalEscalation.id == escalation.id,
                ClinicalEscalation.tenant_id == uuid.UUID(tenant_id),
                ClinicalEscalation.status == "OPEN",
                ClinicalEscalation.teleconsultation_offered_at.is_(None),
            ],
            {"teleconsultation_offered_at": _now()},
        )
        if affected:
            await _audit(
                db,
                tenant_id=tenant_id,
                subject_abha_ref=f"escalation:{escalation.subject_ref_hash}",
                acting_principal="clinical-escalation-fallback",
                correlation_id=escalation.correlation_id,
                action="TELECONSULTATION_OFFERED",
                entity_name="clinical_escalation",
                entity_id=str(escalation.id),
                details={"delayed_seconds": CLINICIAN_RESPONSE_WINDOW_MS / 1000},
            )
            offered_at: datetime | None = _now()  # the old code stamps a second new Date(), not the stored value
        else:
            offered_at = escalation.teleconsultation_offered_at
    else:
        offered_at = escalation.teleconsultation_offered_at
    fallback = (offered_at or None) if eligible and not responded else None
    nearby = await emergency_facilities_for_session(db, tenant_id, session_id)
    return {
        "reviewRequested": True,
        "teleconsultationOffered": eligible and not responded,
        "teleconsultationConfigured": False,
        "clinicalChatState": "CLINICIAN_CONNECTED" if responded else "WAITING_FOR_CLINICIAN",
        "clinicianResponseDeadline": js_iso(deadline),
        "firstClinicianResponseAt": js_iso(first) if first else None,
        "fallbackShownAt": js_iso(fallback) if fallback else None,
        "nearbyFacilities": nearby,
        "messages": _messages_json(messages),
    }


async def request_teleconsultation(
    db: AsyncSession, tenant_id: str, session_id: str, external_id: str | None
) -> dict[str, Any]:
    state = await patient_fallback_state(db, tenant_id, session_id, external_id)
    if not state["reviewRequested"] or not state["teleconsultationOffered"]:
        raise bad_request("TELECONSULTATION_FALLBACK_NOT_AVAILABLE")
    escalation = await _latest(db, tenant_id, session_id, open_only=True)
    if escalation is None:
        raise bad_request("TELECONSULTATION_FALLBACK_NOT_AVAILABLE")
    if not escalation.teleconsultation_requested_at:
        affected = await _mark(
            db,
            [
                ClinicalEscalation.id == escalation.id,
                ClinicalEscalation.tenant_id == uuid.UUID(tenant_id),
                ClinicalEscalation.teleconsultation_requested_at.is_(None),
            ],
            {"teleconsultation_requested_at": _now()},
        )
        if affected:
            await _audit(
                db,
                tenant_id=tenant_id,
                subject_abha_ref=f"escalation:{escalation.subject_ref_hash}",
                acting_principal="patient",
                correlation_id=escalation.correlation_id,
                action="TELECONSULTATION_REQUESTED",
                entity_name="clinical_escalation",
                entity_id=str(escalation.id),
                details={"integration_configured": False},
            )
    # No STARTED or FAILED event: no real provider is configured or invoked.
    return {"teleconsultationConfigured": False}


# ---- createFromSafety (never called on the live branch, known-quirks Q5; ported as is, migration guide §6) ----


async def create_from_safety(
    db: AsyncSession,
    *,
    identity: HostIdentity,
    turn: ConversationTurn,
    safety: Any,
    sanitized_input_text: str,
    structured_response: dict[str, Any] | None = None,
) -> ClinicalEscalation | None:
    """createFromSafety(params): persists an existing SafetyGate escalation as an OPEN review case."""
    import re

    from app.modules.audit.service import hash_subject

    if safety.status != "ESCALATION_REQUIRED":
        return None
    rule_id = safety.rule_id or "ESCALATION"
    escalation = ClinicalEscalation(
        tenant_id=uuid.UUID(identity.tenant_id),
        turn_id=turn.id,
        session_id=turn.session_id,
        subject_ref_hash=hash_subject(turn.subject_ref)[0],
        correlation_id=safety.correlation_id,
        # Existing HIGH rules create T1 cases; this does not define any new clinical rule.
        tier="T1" if safety.severity == "HIGH" else "T2",
        clinical_category=re.sub(r"_\d+$", "", rule_id),
        rule_id=rule_id,
        rule_version=safety.rule_version,
        language=safety.language,
        sanitized_input_text=sanitized_input_text if turn.conversation_retention_granted else None,
        patient_safe_response=safety.patient_safe_message,
        original_patient_response=safety.patient_safe_message,
        original_response_context=_response_context(structured_response or {}),
        status="OPEN",
        review_history=[{"action": "CREATED", "at": js_iso(_now())}],
    )
    db.add(escalation)
    await db.flush()
    turn.clinical_escalation_id = escalation.id
    turn.speaker = "PATIENT"
    await db.commit()
    await _audit(
        db,
        tenant_id=identity.tenant_id,
        subject_abha_ref=turn.subject_ref,
        speaker=turn.speaker,
        acting_principal=identity.external_id,
        correlation_id=safety.correlation_id,
        action="clinical_escalation_created",
        entity_name="clinical_escalation",
        entity_id=str(escalation.id),
        details={
            "tier": escalation.tier,
            "clinical_category": escalation.clinical_category,
            "rule_id": escalation.rule_id,
            "rule_version": escalation.rule_version,
            "safety_status": safety.status,
        },
    )
    return escalation
