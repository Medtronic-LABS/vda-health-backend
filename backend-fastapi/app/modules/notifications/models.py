"""src/database/entities/mobile-push-device.entity.ts and prescription-push-delivery.entity.ts"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class MobilePushDevice(Base):
    __tablename__ = "mobile_push_devices"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    user_id: Mapped[uuid.UUID] = mapped_column("userId", UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column("tokenHash", String(64), unique=True)
    token: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(String(16), server_default=text("'android'"))
    disabled_at: Mapped[datetime | None] = mapped_column("disabledAt", DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PrescriptionPushDelivery(Base):
    __tablename__ = "prescription_push_deliveries"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    user_id: Mapped[uuid.UUID] = mapped_column("userId", UUID(as_uuid=True))
    prescription_id: Mapped[uuid.UUID] = mapped_column("prescriptionId", UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(24))
    device_id: Mapped[uuid.UUID] = mapped_column("deviceId", UUID(as_uuid=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        "nextAttemptAt", DateTime(timezone=True), server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column("deliveredAt", DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
