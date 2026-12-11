"""src/database/entities/session.entity.ts"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    external_id: Mapped[str] = mapped_column("externalId", String)
    subject_abha_ref: Mapped[str] = mapped_column("subjectAbhaRef", String)
    speaker: Mapped[str] = mapped_column(String)
    assist_context_id: Mapped[str | None] = mapped_column("assistContextId", String, nullable=True)
    consent_artifact_id: Mapped[uuid.UUID] = mapped_column("consentArtifactId", UUID(as_uuid=True))
    locale_hint: Mapped[str | None] = mapped_column("localeHint", String, nullable=True)
    device_class: Mapped[str | None] = mapped_column("deviceClass", String, nullable=True)
    medication_state: Mapped[dict[str, Any]] = mapped_column(
        "medicationState", JSONB, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String, server_default=text("'ACTIVE'"))
    idle_expires_at: Mapped[datetime] = mapped_column("idleExpiresAt", DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column("absoluteExpiresAt", DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column("closedAt", DateTime(timezone=True), nullable=True)
