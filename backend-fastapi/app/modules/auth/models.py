"""Tables used by auth. Mapped onto the existing schema (src/database/entities/*.entity.ts); never altered from here."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, SmallInteger, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String


class Tenant(Base):
    """src/database/entities/tenant.entity.ts"""

    __tablename__ = "tenants"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(String(255), unique=True)
    domain: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(50), server_default=text("'ACTIVE'"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MobileUser(Base):
    """src/database/entities/mobile-user.entity.ts"""

    __tablename__ = "mobile_users"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    full_name: Mapped[str] = mapped_column("fullName", String(120))
    phone: Mapped[str] = mapped_column(String(10), unique=True)
    pin_hash: Mapped[str] = mapped_column("pinHash", String(255))
    age: Mapped[int] = mapped_column(SmallInteger)
    gender: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(100))
    district: Mapped[str] = mapped_column(String(100))
    preferred_language: Mapped[str] = mapped_column("preferredLanguage", String(8))
    abha_number: Mapped[str | None] = mapped_column("abhaNumber", String(50), nullable=True)
    is_active: Mapped[bool] = mapped_column("isActive", Boolean, server_default=text("true"))
    failed_login_attempts: Mapped[int] = mapped_column("failedLoginAttempts", SmallInteger, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column("lockedUntil", DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MobileRefreshSession(Base):
    """src/database/entities/mobile-refresh-session.entity.ts"""

    __tablename__ = "mobile_refresh_sessions"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    user_id: Mapped[uuid.UUID] = mapped_column("userId", UUID(as_uuid=True))
    family_id: Mapped[uuid.UUID] = mapped_column("familyId", UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column("tokenHash", String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column("expiresAt", DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column("revokedAt", DateTime(timezone=True), nullable=True)
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column("replacedById", UUID(as_uuid=True), nullable=True)
