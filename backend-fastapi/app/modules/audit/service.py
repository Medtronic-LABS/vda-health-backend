"""Audit trail, ported from src/audit/audit.service.ts and src/audit/services/*.

Every audit row stores an HMAC of the subject reference, never the reference itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, func, select, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import get_settings
from app.core.db import Base, sessionmaker
from app.core.db import NodeString as String

logger = logging.getLogger("AuditService")


class AuditEvent(Base):
    """src/database/entities/audit-event.entity.ts"""

    __tablename__ = "audit_events"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    subject_abha_ref_hash: Mapped[str] = mapped_column("subjectAbhaRefHash", String(255))
    speaker: Mapped[str | None] = mapped_column(String(50), nullable=True)
    acting_principal: Mapped[str] = mapped_column("actingPrincipal", String(255))
    correlation_id: Mapped[str] = mapped_column("correlationId", String(255))
    action: Mapped[str] = mapped_column(String(100))
    entity_name: Mapped[str] = mapped_column("entityName", String(100))
    entity_id: Mapped[str | None] = mapped_column("entityId", String(255), nullable=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    hmac_key_id: Mapped[str] = mapped_column("hmacKeyId", String(50))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def hash_subject(subject: str) -> tuple[str, str]:
    settings = get_settings()
    key_id = settings.audit_hmac_key_id or "v1"
    secret = settings.audit_hmac_secret or "dev-hmac-secret-key-123"
    return hmac.new(secret.encode(), subject.encode(), hashlib.sha256).hexdigest(), key_id


async def log_event(
    db: AsyncSession,
    *,
    tenant_id: str,
    subject_abha_ref: str,
    acting_principal: str,
    correlation_id: str,
    action: str,
    entity_name: str,
    speaker: str | None = None,
    entity_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    digest, key_id = hash_subject(subject_abha_ref)
    event = AuditEvent(
        tenant_id=uuid.UUID(tenant_id),
        subject_abha_ref_hash=digest,
        speaker=speaker or None,
        acting_principal=acting_principal,
        correlation_id=correlation_id,
        action=action,
        entity_name=entity_name,
        entity_id=entity_id or None,
        details=details or None,
        hmac_key_id=key_id,
    )
    db.add(event)
    await db.commit()
    logger.info("Audit Logged: action=%s correlationId=%s keyId=%s", action, correlation_id, key_id)
    return event


# ---- background exporter (AuditExporterService + DevelopmentAuditExporter) ---------------------------


def _dev_export(events: list[AuditEvent]) -> tuple[int, bool]:
    if not events:
        return 0, True
    logger.info("[DEV_AUDIT_EXPORTER] Processing batch export count=%s", len(events))
    import json

    for evt in events:
        details = json.dumps(evt.details or {})
        if "@" in details or "Bearer " in details or "0x" in details:
            logger.warning("[DEV_AUDIT_EXPORTER] Detected potential sensitive token in audit id=%s", evt.id)
    return len(events), True


async def process_export_batch() -> int:
    settings = get_settings()
    try:
        async with sessionmaker()() as db:
            events = list(
                (
                    await db.execute(
                        select(AuditEvent)
                        .order_by(AuditEvent.timestamp.desc())
                        .limit(settings.audit_export_batch_size or 50)
                    )
                ).scalars()
            )
        if not events:
            return 0
        max_retries = settings.audit_export_max_retries or 3
        for attempt in range(1, max_retries + 1):
            try:
                _, ok = _dev_export(events)
                if ok:
                    return len(events)
            except Exception as exc:
                logger.warning("Audit export attempt %s/%s failed: %s", attempt, max_retries, exc)
        logger.error("Audit batch export failed after %s retries. Records remain preserved in DB.", max_retries)
        return 0
    except Exception as exc:
        logger.warning("Audit batch retrieval failed: %s", exc)
        return 0


async def exporter_loop(stop: asyncio.Event) -> None:
    settings = get_settings()
    if not settings.audit_export_enabled:
        logger.info("Audit event background export is disabled.")
        return
    interval = (settings.audit_export_interval_ms or 5000) / 1000
    logger.info("Starting background audit exporter loop intervalMs=%s", int(interval * 1000))
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
        if not stop.is_set():
            await process_export_batch()
