"""src/database/entities/facility*.entity.ts"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, DateTime, Numeric, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class Facility(Base):
    __tablename__ = "facilities"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    facility_id: Mapped[str] = mapped_column("facilityId", String)
    name: Mapped[str] = mapped_column(String)
    state: Mapped[str | None] = mapped_column(String, nullable=True)
    district: Mapped[str | None] = mapped_column(String, nullable=True)
    city: Mapped[str | None] = mapped_column(String, nullable=True)
    locality: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_number: Mapped[str | None] = mapped_column("contactNumber", String, nullable=True)
    hospital_type: Mapped[str | None] = mapped_column("hospitalType", String, nullable=True)
    empanelment_type: Mapped[str | None] = mapped_column("empanelmentType", String, nullable=True)
    pmjay_status: Mapped[bool | None] = mapped_column("pmjayStatus", Boolean, nullable=True)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7), nullable=True)
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7), nullable=True)
    emergency_available: Mapped[bool | None] = mapped_column("emergencyAvailable", Boolean, nullable=True)
    supported_services: Mapped[list[str] | None] = mapped_column("supportedServices", JSONB, nullable=True)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column("sourceDocumentId", UUID(as_uuid=True), nullable=True)
    source_version: Mapped[str | None] = mapped_column("sourceVersion", String, nullable=True)
    source_url: Mapped[str | None] = mapped_column("sourceUrl", String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    speciality_codes: Mapped[list[str] | None] = mapped_column("specialityCodes", JSONB, nullable=True)
    source_updated_at: Mapped[datetime | None] = mapped_column(
        "sourceUpdatedAt", DateTime(timezone=True), nullable=True
    )


class FacilityIphsOverlay(Base):
    __tablename__ = "facility_iphs_overlays"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    facility_id: Mapped[uuid.UUID] = mapped_column("facilityId", UUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String)
    iphs_level: Mapped[str] = mapped_column("iphsLevel", String, server_default=text("'UNKNOWN'"))
    iphs_classification: Mapped[str] = mapped_column("iphsClassification", String, server_default=text("'UNKNOWN'"))
    iphs_services: Mapped[dict[str, Any]] = mapped_column("iphsServices", JSONB)
    emergency_capability: Mapped[str] = mapped_column("emergencyCapability", String, server_default=text("'UNKNOWN'"))
    referral_level: Mapped[str] = mapped_column("referralLevel", String, server_default=text("'UNKNOWN'"))
    iphs_source: Mapped[str] = mapped_column("iphsSource", String, server_default=text("'IPHS 2022'"))
    iphs_verified: Mapped[bool] = mapped_column("iphsVerified", Boolean, server_default=text("false"))
    classification_basis: Mapped[str | None] = mapped_column("classificationBasis", String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FacilityScheme(Base):
    __tablename__ = "facility_schemes"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    facility_id: Mapped[uuid.UUID] = mapped_column("facilityId", UUID(as_uuid=True))
    scheme: Mapped[str] = mapped_column(String)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    source_url: Mapped[str | None] = mapped_column("sourceUrl", String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
