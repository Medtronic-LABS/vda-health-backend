"""Consent artifacts, ported from src/consent/consent.service.ts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Select, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.errors import forbidden


class ConsentArtifact(Base):
    """src/database/entities/consent-artifact.entity.ts"""

    __tablename__ = "consent_artifacts"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    subject_id: Mapped[str] = mapped_column("subjectId", String(255))
    consent_version: Mapped[str] = mapped_column("consentVersion", String(50))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String))
    language: Mapped[str] = mapped_column(String(10))
    delivery_mode: Mapped[str] = mapped_column("deliveryMode", String(50))
    retention_info: Mapped[dict[str, Any]] = mapped_column("retentionInfo", JSONB)
    status: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    withdrawn_at: Mapped[datetime | None] = mapped_column("withdrawnAt", DateTime(timezone=True), nullable=True)


async def create_consent(
    db: AsyncSession, tenant_id: str, subject_id: str, version: str, language: str, retention_info: dict[str, Any]
) -> ConsentArtifact:
    consent = ConsentArtifact(
        tenant_id=uuid.UUID(tenant_id),
        subject_id=subject_id,
        consent_version=version,
        scopes=["record_read", "conversation_retention"],
        language=language,
        delivery_mode="text",
        retention_info=retention_info,
        status="ACTIVE",
    )
    db.add(consent)
    await db.commit()
    return consent


async def ensure_mobile_pilot_consent(
    db: AsyncSession, tenant_id: str, subject_id: str, language: str
) -> ConsentArtifact:
    def query() -> Select[Any]:
        return (
            select(ConsentArtifact)
            .where(
                ConsentArtifact.tenant_id == uuid.UUID(tenant_id),
                ConsentArtifact.subject_id == subject_id,
                ConsentArtifact.status == "ACTIVE",
                ConsentArtifact.consent_version == "mobile-pilot-v1",
            )
            .limit(1)
        )

    existing: ConsentArtifact | None = (await db.execute(query())).scalar_one_or_none()
    if existing:
        return existing
    try:
        return await create_consent(
            db, tenant_id, subject_id, "mobile-pilot-v1", language, {"mode": "mobile-pilot-profile"}
        )
    except IntegrityError as exc:
        # A unique partial index makes simultaneous first-session requests converge on one artifact.
        await db.rollback()
        if "23505" not in str(getattr(exc.orig, "sqlstate", "")) and "23505" not in str(exc.orig):
            raise
        concurrent: ConsentArtifact | None = (await db.execute(query())).scalar_one_or_none()
        if concurrent:
            return concurrent
        raise


async def validate_consent(
    db: AsyncSession, consent_id: str, tenant_id: str, subject_id: str, required_scopes: list[str] | None = None
) -> ConsentArtifact:
    consent = (
        await db.execute(select(ConsentArtifact).where(ConsentArtifact.id == uuid.UUID(consent_id)))
    ).scalar_one_or_none()
    if (
        consent is None
        or str(consent.tenant_id) != tenant_id
        or consent.subject_id != subject_id
        or consent.status != "ACTIVE"
    ):
        raise forbidden("CONSENT_MISSING")
    if required_scopes and not all(s in consent.scopes for s in required_scopes):
        raise forbidden("CONSENT_MISSING")
    return consent
