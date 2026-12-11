"""Ported from src/sessions/sessions.service.ts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import HttpError, bad_request, forbidden, not_found
from app.core.security.identity import HostIdentity
from app.modules.audit.service import log_event
from app.modules.consent.service import ensure_mobile_pilot_consent, validate_consent
from app.modules.sessions.models import Session

IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=4)


async def create_session(db: AsyncSession, dto: dict[str, Any], identity: HostIdentity, correlation_id: str) -> Session:
    is_mobile = identity.auth_type == "MOBILE"
    external_id = identity.external_id if is_mobile else dto.get("external_id")
    subject = identity.subject_abha_ref if is_mobile else dto.get("subject_abha_ref")
    if not external_id or not subject:
        raise bad_request("INVALID_SESSION_SUBJECT")
    settings = get_settings()
    synthetic_dev = (
        settings.node_env == "development"
        and settings.dev_auth_enabled
        and (subject.startswith("synthetic:") or subject.startswith("local-file:"))
    )
    speaker = dto.get("speaker")
    if subject != identity.subject_abha_ref and not synthetic_dev:
        await log_event(
            db,
            tenant_id=identity.tenant_id,
            subject_abha_ref=subject,
            speaker=speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="consent_failure",
            entity_name="session",
            details={"reason": "subject_abha_ref mismatch with host context"},
        )
        raise forbidden("TENANT_ACCESS_DENIED")
    if speaker not in ("self", "assisted"):
        raise bad_request("INVALID_SPEAKER")
    if speaker == "assisted" and not dto.get("assist_context_id"):
        raise bad_request("INVALID_ASSIST_CONTEXT")
    mobile_consent = (
        await ensure_mobile_pilot_consent(
            db, identity.tenant_id, identity.external_id, identity.preferred_language or dto.get("locale_hint") or "hi"
        )
        if is_mobile
        else None
    )
    consent_id = str(mobile_consent.id) if mobile_consent else dto.get("consent_artefact_id")
    if not consent_id:
        raise bad_request("CONSENT_MISSING")
    try:
        await validate_consent(db, consent_id, identity.tenant_id, identity.external_id, ["record_read"])
        await log_event(
            db,
            tenant_id=identity.tenant_id,
            subject_abha_ref=subject,
            speaker=speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="consent_validated",
            entity_name="consent_artifact",
            entity_id=consent_id,
        )
    except Exception as exc:
        await db.rollback()
        msg = exc.message if isinstance(exc, HttpError) else (str(exc) or "Consent validation failed")
        await log_event(
            db,
            tenant_id=identity.tenant_id,
            subject_abha_ref=subject,
            speaker=speaker,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action="consent_failure",
            entity_name="consent_artifact",
            entity_id=consent_id,
            details={"error": msg},
        )
        raise
    now = datetime.now(UTC)
    session = Session(
        tenant_id=uuid.UUID(identity.tenant_id),
        external_id=external_id,
        subject_abha_ref=subject,
        speaker=speaker,
        assist_context_id=dto.get("assist_context_id") or None,
        consent_artifact_id=uuid.UUID(consent_id),
        locale_hint=dto.get("locale_hint") or identity.preferred_language or None,
        device_class=dto.get("device_class") or None,
        status="ACTIVE",
        idle_expires_at=now + IDLE,
        absolute_expires_at=now + ABSOLUTE,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    await log_event(
        db,
        tenant_id=identity.tenant_id,
        subject_abha_ref=subject,
        speaker=speaker,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="session_created",
        entity_name="session",
        entity_id=str(session.id),
    )
    return session


async def get_session(db: AsyncSession, session_id: str) -> Session | None:
    # A non-UUID id fails inside Postgres in the old code (500); uuid.UUID raises the same way here.
    return (await db.execute(select(Session).where(Session.id == uuid.UUID(session_id)))).scalar_one_or_none()


async def close_session(db: AsyncSession, session_id: str, identity: HostIdentity, correlation_id: str) -> None:
    session = await get_session(db, session_id)
    if session is None:
        raise not_found("SESSION_NOT_FOUND")
    if str(session.tenant_id) != identity.tenant_id or session.external_id != identity.external_id:
        raise forbidden("TENANT_ACCESS_DENIED")
    if session.status == "CLOSED":
        return
    session.status = "CLOSED"
    session.closed_at = datetime.now(UTC)
    await db.commit()
    await log_event(
        db,
        tenant_id=identity.tenant_id,
        subject_abha_ref=session.subject_abha_ref,
        speaker=session.speaker,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="session_closed",
        entity_name="session",
        entity_id=str(session.id),
    )
