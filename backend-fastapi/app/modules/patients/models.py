"""src/database/entities/synthetic-patient.entity.ts and synthetic-feedback.entity.ts"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, ClassVar

from sqlalchemy import Boolean, Date, DateTime, Integer, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.jsjson import js_iso


class SyntheticPatient(Base):
    __tablename__ = "synthetic_patients"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    synthetic_patient_id: Mapped[str] = mapped_column("syntheticPatientId", String, unique=True)
    name: Mapped[str] = mapped_column(String)
    age: Mapped[int] = mapped_column(Integer)
    date_of_birth: Mapped[date | None] = mapped_column("dateOfBirth", Date, nullable=True)
    gender: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    district: Mapped[str] = mapped_column(String)
    city: Mapped[str | None] = mapped_column(String, nullable=True)
    locality: Mapped[str | None] = mapped_column(String, nullable=True)
    language: Mapped[str] = mapped_column(String, server_default=text("'hi'"))
    timezone: Mapped[str] = mapped_column(String, server_default=text("'Asia/Kolkata'"))
    phone_number: Mapped[str | None] = mapped_column("phoneNumber", String, nullable=True)
    clinical_profile: Mapped[dict[str, Any]] = mapped_column(
        "clinicalProfile", JSONB, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # entity property name -> attribute name (what TypeORM serialises)
    FIELDS: ClassVar[dict[str, str]] = {
        "id": "id",
        "tenantId": "tenant_id",
        "syntheticPatientId": "synthetic_patient_id",
        "name": "name",
        "age": "age",
        "dateOfBirth": "date_of_birth",
        "gender": "gender",
        "state": "state",
        "district": "district",
        "city": "city",
        "locality": "locality",
        "language": "language",
        "timezone": "timezone",
        "phoneNumber": "phone_number",
        "clinicalProfile": "clinical_profile",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, attr in self.FIELDS.items():
            value = getattr(self, attr)
            if isinstance(value, uuid.UUID):
                value = str(value)
            elif isinstance(value, datetime):
                value = js_iso(value)
            elif isinstance(value, date):
                value = value.isoformat()  # node-postgres returns `date` columns as 'YYYY-MM-DD' strings
            out[key] = value
        return out


class SyntheticPatientFeedback(Base):
    __tablename__ = "synthetic_patient_feedback"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    synthetic_patient_id: Mapped[str] = mapped_column("syntheticPatientId", String)
    session_id: Mapped[uuid.UUID] = mapped_column("sessionId", UUID(as_uuid=True))
    response_id: Mapped[str | None] = mapped_column("responseId", String, nullable=True)
    helpful: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
