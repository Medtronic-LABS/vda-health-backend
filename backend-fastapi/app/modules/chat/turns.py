"""Turn pipeline: safety gate on raw input -> PII redaction -> Transaction 1 (register) -> processor -> formatter ->
Transaction 2 (resolve).
Ported from src/conversations/turns.service.ts and src/conversations/processors/ai-conversation-processor.ts.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import sessionmaker
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.core.jsjson import js_iso, js_stringify
from app.core.security.identity import HostIdentity
from app.modules.audit.service import log_event
from app.modules.chat.approved_answers import approved_answer_topic, bmi_answer
from app.modules.chat.formatter import ConversationResponseFormatter, explicitly_requested_language
from app.modules.chat.models import ConversationTurn
from app.modules.consent.service import ConsentArtifact
from app.modules.prescriptions.models import MedicalReport
from app.modules.safety.gate import evaluate_safety
from app.modules.safety.pii import sanitize_text
from app.modules.sessions.models import Session

logger = logging.getLogger("TurnsService")
formatter = ConversationResponseFormatter()
REPORT_DELETED = "This report was deleted. Its answer is no longer available."


async def _audit(**kwargs: Any) -> None:
    """AuditService.logEvent: its own connection, outside the caller's transaction (as the old repository did)."""
    async with sessionmaker()() as audit_db:
        await log_event(audit_db, **kwargs)


async def _record_emergency_audit(action: str, correlation_id: str, record: Callable[[], Awaitable[None]]) -> None:
    """Audit observability must not suppress a deterministic emergency response."""
    try:
        await record()
    except Exception as err:
        logger.error(
            "Emergency audit failed action=%s correlationId=%s reason=%s", action, correlation_id, _message(err)
        )


def _message(err: BaseException) -> str:
    """error.message"""
    message = getattr(err, "message", None)
    return message if isinstance(message, str) else str(err)


def _utf16_slice(value: str, end: int) -> str:
    return value.encode("utf-16-le", "surrogatepass")[: end * 2].decode("utf-16-le", "replace")


# ---- AiConversationProcessor.processTurn -------------------------------------------------------------------


async def process_turn(
    db: AsyncSession,
    session_id: str,
    input_text: str,
    correlation_id: str,
    identity: HostIdentity,
    consent_artifact_id: str,
    prescription_id: str | None = None,
    prescription_context_required: bool | None = None,
    report_id: str | None = None,
    selected_language: str | None = None,
) -> dict[str, Any]:
    logger.info("[AiProcessor] Processing turn for sessionId=%s", session_id)
    if report_id:
        from app.modules.reports.service import answer_question

        return await answer_question(db, session_id, report_id, identity, input_text)
    # Clinically approved fixed answers come from the orchestrator, after its safety and identity gates.
    if not approved_answer_topic(input_text) and not bmi_answer(input_text):
        from app.modules.chat.asha import maybe_answer

        requested = explicitly_requested_language(input_text)
        education = await maybe_answer(
            db, input_text, identity, correlation_id, requested if requested is not None else selected_language
        )
        if education:
            return education
    from app.modules.chat.orchestrator import Orchestrator, OrchestratorRequest

    result = await Orchestrator(db).orchestrate_turn(
        OrchestratorRequest(
            session_id=session_id,
            input_text=input_text,
            correlation_id=correlation_id,
            identity=identity,
            vda_consent_artifact_id=consent_artifact_id,
            prescription_id=prescription_id,
            prescription_context_required=prescription_context_required,
            language=selected_language,
        )
    )
    return {k: result.get(k) for k in ("responseType", "content", "intent", "selectedAgent", "safetyStatus")}


# ---- TurnsService ---------------------------------------------------------------------------------------------


async def register_turn(
    session_id: str,
    dto: dict[str, Any],
    idempotency_key: str | None,
    identity: HostIdentity,
    correlation_id: str,
    sanitized_input_text: str | None = None,
    safety_status: str = "SAFE",
) -> tuple[ConversationTurn, bool]:
    """Transaction 1. Returns (turn, alreadyRegistered). Any error rolls the whole transaction back, including
    the CLOSED status written for an expired session (as in the old code)."""
    async with sessionmaker()() as tx, tx.begin():
        if dto["input_text"] == "trigger-tx1-failure":
            raise RuntimeError("Simulated Database Crash in Transaction 1")
        session = (
            await tx.execute(select(Session).where(Session.id == uuid.UUID(session_id)).with_for_update())
        ).scalar_one_or_none()
        if not session:
            raise not_found("SESSION_NOT_FOUND")
        if str(session.tenant_id) != identity.tenant_id or session.external_id != identity.external_id:
            raise forbidden("TENANT_ACCESS_DENIED")
        if session.status == "CLOSED":
            raise forbidden("SESSION_CLOSED")
        now = datetime.now(UTC)
        now = now.replace(microsecond=now.microsecond // 1000 * 1000)  # JS Date precision
        if now > session.idle_expires_at or now > session.absolute_expires_at:
            session.status = "CLOSED"
            session.closed_at = now
            await tx.flush()
            raise forbidden("SESSION_EXPIRED")
        if dto.get("speaker") and dto["speaker"] != session.speaker:
            raise bad_request("INVALID_SPEAKER")
        if dto.get("subject_ref") and dto["subject_ref"] != session.subject_abha_ref:
            raise forbidden("TENANT_ACCESS_DENIED")

        consent = (
            await tx.execute(select(ConsentArtifact).where(ConsentArtifact.id == session.consent_artifact_id))
        ).scalar_one_or_none()
        if (
            not consent
            or consent.tenant_id != session.tenant_id
            or consent.subject_id != identity.external_id
            or consent.status != "ACTIVE"
            or "record_read" not in consent.scopes
        ):
            raise forbidden("CONSENT_MISSING")

        if idempotency_key:
            existing = (
                await tx.execute(
                    select(ConversationTurn).where(
                        ConversationTurn.session_id == session.id, ConversationTurn.idempotency_key == idempotency_key
                    )
                )
            ).scalar_one_or_none()
            if existing:
                return existing, True

        report_id = dto.get("report_id")
        if report_id:
            if (
                identity.auth_type != "MOBILE"
                or not identity.mobile_user_id
                or session.subject_abha_ref != f"mobile-user:{identity.mobile_user_id}"
            ):
                raise forbidden("MOBILE_PATIENT_REQUIRED")
            report = (
                await tx.execute(
                    select(MedicalReport)
                    .where(
                        MedicalReport.id == uuid.UUID(report_id),
                        MedicalReport.tenant_id == uuid.UUID(identity.tenant_id),
                        MedicalReport.patient_ref == session.subject_abha_ref,
                    )
                    .with_for_update(read=True)
                )
            ).scalar_one_or_none()
            if not report:
                raise not_found("REPORT_NOT_FOUND")

        retention = not report_id and "conversation_retention" in consent.scopes
        last = (
            await tx.execute(
                select(ConversationTurn)
                .where(ConversationTurn.session_id == session.id)
                .order_by(ConversationTurn.turn_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        next_number = last.turn_number + 1 if last else 1

        target_idle = now + timedelta(minutes=30)
        session.idle_expires_at = (
            session.absolute_expires_at if target_idle > session.absolute_expires_at else target_idle
        )

        turn = ConversationTurn(
            session_id=session.id,
            report_id=uuid.UUID(report_id) if report_id else None,
            turn_number=next_number,
            correlation_id=correlation_id,
            speaker=session.speaker,
            subject_ref=session.subject_abha_ref,
            input_text=(sanitized_input_text if sanitized_input_text is not None else dto["input_text"])
            if retention
            else None,
            output_text=None,
            response_type="text",
            latency=0,
            safety_status=safety_status,
            status="PROCESSING",
            idempotency_key=idempotency_key or None,
            conversation_retention_granted=retention,
            processing_started_at=now,
        )
        tx.add(turn)
        await tx.flush()
        await tx.refresh(turn)

        await _audit(
            tenant_id=str(session.tenant_id),
            subject_abha_ref=session.subject_abha_ref,
            speaker=session.speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="turn_received",
            entity_name="session",
            entity_id=str(session.id),
            details={"turn_number": next_number},
        )
        return turn, False


async def resolve_turn(
    turn_id: uuid.UUID,
    result: dict[str, Any],
    correlation_id: str,
    identity: HostIdentity,
    status: str = "COMPLETED",
) -> ConversationTurn:
    """Transaction 2."""
    async with sessionmaker()() as tx, tx.begin():
        turn = (await tx.execute(select(ConversationTurn).where(ConversationTurn.id == turn_id))).scalar_one_or_none()
        if not turn:
            raise not_found("TURN_NOT_FOUND")
        if turn.status == "REDACTED":
            return turn
        if turn.report_id:
            report = (
                await tx.execute(
                    select(MedicalReport)
                    .where(
                        MedicalReport.id == turn.report_id,
                        MedicalReport.tenant_id == uuid.UUID(identity.tenant_id),
                        MedicalReport.patient_ref == turn.subject_ref,
                    )
                    .with_for_update(read=True)
                )
            ).scalar_one_or_none()
            if not report:
                turn.status = "REDACTED"
                turn.report_id = None
                turn.input_text = None
                turn.output_text = None
                # `selectedAgent = undefined` is skipped by TypeORM's save: the column keeps its value.
                await tx.flush()
                return turn
        now = datetime.now(UTC)
        started = turn.processing_started_at
        latency = int((now - started).total_seconds() * 1000) if started else 0
        turn.status = status
        turn.response_type = result["responseType"]
        turn.output_text = (
            js_stringify(result["content"]) if turn.conversation_retention_granted and not turn.report_id else None
        )
        # `x || undefined`: TypeORM leaves the column unchanged for undefined.
        if result.get("intent"):
            turn.intent = result["intent"]
        if result.get("selectedAgent"):
            turn.selected_agent = result["selectedAgent"]
        turn.latency = latency
        turn.safety_status = result["safetyStatus"]
        await tx.flush()
        await _audit(
            tenant_id=identity.tenant_id,
            subject_abha_ref=turn.subject_ref,
            speaker=turn.speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="turn_processed",
            entity_name="conversation_turn",
            entity_id=str(turn.id),
            details={"turn_number": turn.turn_number, "latency": latency},
        )
        return turn


async def fail_turn(turn_id: uuid.UUID, error: BaseException, correlation_id: str, identity: HostIdentity) -> None:
    async with sessionmaker()() as tx, tx.begin():
        turn = (
            await tx.execute(select(ConversationTurn).where(ConversationTurn.id == turn_id).with_for_update())
        ).scalar_one_or_none()
        if not turn or turn.status == "REDACTED":
            return
        message = _message(error)
        turn.status = "REJECTED"
        turn.intent = "processing-failure"
        if turn.report_id:
            turn.selected_agent = "report-processing-failure"
        else:
            turn.selected_agent = _utf16_slice(message, 100) if message else "unknown-error"
        await tx.flush()
        await _audit(
            tenant_id=identity.tenant_id,
            subject_abha_ref=turn.subject_ref,
            speaker=turn.speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="turn_rejected",
            entity_name="conversation_turn",
            entity_id=str(turn.id),
            details={"reason": "Report processing failed" if turn.report_id else (message or "Processing failed")},
        )


def _response(turn: ConversationTurn, content: Any, **override: Any) -> dict[str, Any]:
    out = {
        "turn_number": turn.turn_number,
        "session_id": str(turn.session_id),
        "response_type": turn.response_type,
        "content": content,
        "correlation_id": turn.correlation_id,
        "safety_status": turn.safety_status,
        "intent": turn.intent or None,
        "selected_agent": turn.selected_agent or None,
        "latency": turn.latency,
        "created_at": js_iso(turn.created_at),
    }
    out.update(override)
    return out


async def execute_turn_pipeline(
    db: AsyncSession,
    session_id: str,
    dto: dict[str, Any],
    idempotency_key: str | None,
    identity: HostIdentity,
    correlation_id: str,
) -> dict[str, Any]:
    # Safety receives raw input first; raw text is never persisted or logged here.
    safety = evaluate_safety(dto["input_text"], correlation_id, dto.get("language"))
    if safety.status == "INVALID_INPUT":  # before any turn is created
        raise bad_request(safety.patient_safe_message or "INVALID_INPUT")
    pii = sanitize_text(dto["input_text"])
    safety_status = {"ESCALATION_REQUIRED": "ESCALATED_BY_RULE", "WITHHOLD": "WITHHELD_QUALITY"}.get(
        safety.status, "SAFE"
    )

    turn, already = await register_turn(
        session_id, dto, idempotency_key, identity, correlation_id, pii.sanitized_text, safety_status
    )
    session = (await db.execute(select(Session).where(Session.id == uuid.UUID(session_id)))).scalar_one_or_none()
    if not session:
        raise not_found("SESSION_NOT_FOUND")
    if already and turn.status not in ("COMPLETED", "WITHHELD"):
        raise conflict("TURN_IN_PROGRESS" if turn.status == "PROCESSING" else "TURN_NOT_REPLAYABLE")

    if turn.status in ("COMPLETED", "WITHHELD"):  # idempotency DB hit
        stored: Any = (
            {"summary": "This report answer is not retained. Please ask again while the report is available."}
            if dto.get("report_id")
            else {}
        )
        try:
            if not dto.get("report_id") and turn.output_text:
                stored = json.loads(turn.output_text)
        except ValueError:
            stored = {"text": turn.output_text}
        return _response(turn, stored)

    escalation = safety.status == "ESCALATION_REQUIRED"
    audit_base = {
        "tenant_id": identity.tenant_id,
        "subject_abha_ref": turn.subject_ref,
        "speaker": turn.speaker,
        "acting_principal": identity.external_id,
        "correlation_id": correlation_id,
        "entity_name": "conversation_turn",
        "entity_id": str(turn.id),
    }
    if pii.pii_detected:

        async def pii_audit() -> None:
            await _audit(
                **audit_base,
                action="pii_detected",
                details={
                    "pii_categories": pii.detected_pii_categories,
                    "pii_detected_count": len(pii.detected_pii_categories),
                    "status": pii.status,
                    "rule_version": "1.0",
                },
            )

        if escalation:
            await _record_emergency_audit("pii_detected", correlation_id, pii_audit)
        else:
            await pii_audit()

    async def safety_audit() -> None:
        await _audit(
            **audit_base,
            action="safety_evaluated",
            details={
                "status": safety.status,
                "rule_id": safety.rule_id,
                "rule_version": safety.rule_version,
                "severity": safety.severity,
                "action": safety.action,
            },
        )

    if escalation:
        await _record_emergency_audit("safety_evaluated", correlation_id, safety_audit)
    else:
        await safety_audit()

    intent: str | None = None
    selected_agent: str | None = None
    final_status = "COMPLETED"
    content: dict[str, Any]
    if safety.status == "SAFE":
        # Emergency routing is decided only by this turn's fresh SafetyResult.
        try:
            result = await process_turn(
                db,
                session_id,
                pii.sanitized_text,
                correlation_id,
                identity,
                str(session.consent_artifact_id),
                dto.get("prescription_id"),
                dto.get("prescription_context_required"),
                dto.get("report_id"),
                dto.get("language"),
            )
            response_type = result["responseType"]
            content = result["content"]
            intent = result["intent"]
            selected_agent = result["selectedAgent"]
            safety_status = result["safetyStatus"]
        except Exception as err:
            if dto.get("report_id"):
                async with sessionmaker()() as fresh:
                    current = (
                        await fresh.execute(select(ConversationTurn).where(ConversationTurn.id == turn.id))
                    ).scalar_one_or_none()
                if current is not None and current.status == "REDACTED":
                    return _response(
                        current,
                        {"summary": REPORT_DELETED},
                        response_type="text",
                        intent="REPORT_DELETED",
                        selected_agent=None,
                    )
            await fail_turn(turn.id, err, correlation_id, identity)
            raise
    elif escalation:
        response_type = "escalation"
        message = safety.patient_safe_message or "Clinical escalation required."
        content = {
            "summary": message,
            "escalation_id": safety.rule_id or "EMERGENCY_ESCALATION",
            "reason": message,
            "assigned_role": "CLINICIAN",
        }
        intent = "safety-escalation"
        selected_agent = safety.rule_id
        try:
            from app.modules.escalation.service import emergency_facilities_for_session

            facilities = await emergency_facilities_for_session(db, identity.tenant_id, session_id)
            if facilities:
                content["facility_results"] = facilities
        except Exception as err:
            # Best effort; never delays the deterministic emergency response. No raw input or PII in the log.
            await db.rollback()
            logger.error(
                "Emergency facility lookup failed rule=%s correlationId=%s reason=%s",
                safety.rule_id, correlation_id, _message(err),
            )  # fmt: skip

        async def escalated_audit() -> None:
            await _audit(
                **audit_base,
                action="safety_escalated",
                details={
                    "rule_id": safety.rule_id,
                    "rule_version": safety.rule_version,
                    "severity": safety.severity,
                },
            )

        await _record_emergency_audit("safety_escalated", correlation_id, escalated_audit)
    else:  # WITHHOLD; as `summary`, so a Hindi message is not dropped as a wrong English key
        response_type = "text"
        content = {"summary": safety.patient_safe_message or "Response withheld due to safety policies."}
        intent = "safety-withhold"
        selected_agent = safety.rule_id
        final_status = "WITHHELD"
        await _audit(
            **audit_base,
            action="response_withheld",
            details={"rule_id": safety.rule_id, "rule_version": safety.rule_version, "severity": safety.severity},
        )

    if not escalation:
        content = formatter.format_response(
            response_type=response_type,
            content=content,
            intent=intent,
            selected_agent=selected_agent,
            safety_status=safety_status,
            language=dto.get("language"),
            input_text=dto["input_text"],  # only to notice a question asked in another language; never stored
        )["content"]
    elif isinstance(content.get("summary"), str):
        content["spoken_summary"] = formatter.spoken_text(content)

    resolved = await resolve_turn(
        turn.id,
        {
            "responseType": response_type,
            "content": content,
            "intent": intent,
            "selectedAgent": selected_agent,
            "safetyStatus": safety_status,
        },
        correlation_id,
        identity,
        final_status,
    )
    # A deletion may commit just after resolution: recheck the tagged turn before answering.
    latest_status = None
    if dto.get("report_id") and resolved.status != "REDACTED":
        async with sessionmaker()() as fresh:
            latest = (
                await fresh.execute(select(ConversationTurn).where(ConversationTurn.id == resolved.id))
            ).scalar_one_or_none()
            latest_status = latest.status if latest else None
    if resolved.status == "REDACTED" or latest_status == "REDACTED":
        # Only `content` reaches the response; response_type and intent come from the resolved row (old behaviour).
        content = {"summary": REPORT_DELETED}

    try:
        from app.modules.observability.metrics import metrics

        metrics.record_turn(intent or "UNKNOWN", response_type, safety_status, resolved.latency)
        if safety_status == "WITHHELD":
            metrics.record_safety_withheld("MEDICAL_SAFETY")
    except Exception:  # metrics never block the patient response
        logger.debug("metrics failed", exc_info=True)

    return _response(resolved, content)
