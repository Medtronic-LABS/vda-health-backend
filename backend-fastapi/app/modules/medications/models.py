"""src/database/entities/medication.entity.ts and medication-adherence-event.entity.ts.

Columns are declared in entity order, so row_json() emits keys in the order TypeORM serialises them.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class Medication(Base):
    __tablename__ = "medications"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    patient_ref: Mapped[str] = mapped_column("patientRef", String)
    source_prescription_id: Mapped[str] = mapped_column("sourcePrescriptionId", String)
    name: Mapped[str] = mapped_column(String)
    normalized_name: Mapped[str | None] = mapped_column("normalizedName", String, nullable=True)
    strength: Mapped[str | None] = mapped_column(String, nullable=True)
    dosage: Mapped[str | None] = mapped_column(String, nullable=True)
    dosage_form: Mapped[str | None] = mapped_column("dosageForm", String, nullable=True)
    frequency: Mapped[str | None] = mapped_column(String, nullable=True)
    route: Mapped[str | None] = mapped_column(String, nullable=True)
    timing: Mapped[str | None] = mapped_column(String, nullable=True)
    duration: Mapped[str | None] = mapped_column(String, nullable=True)
    start_date: Mapped[datetime | None] = mapped_column("startDate", DateTime(timezone=False), nullable=True)
    end_date: Mapped[datetime | None] = mapped_column("endDate", DateTime(timezone=False), nullable=True)
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, server_default=text("'INACTIVE'"))
    verification_status: Mapped[str] = mapped_column(
        "verificationStatus", String, server_default=text("'VALIDATION_REQUIRED'")
    )
    source_type: Mapped[str] = mapped_column("sourceType", String)
    source_reference: Mapped[str] = mapped_column("sourceReference", String)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    # @UpdateDateColumn: TypeORM sets it to CURRENT_TIMESTAMP only when an UPDATE actually runs.
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MedicationAdherenceEvent(Base):
    __tablename__ = "medication_adherence_events"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    medication_id: Mapped[uuid.UUID] = mapped_column("medicationId", UUID(as_uuid=True))
    patient_ref: Mapped[str] = mapped_column("patientRef", String)
    scheduled_date: Mapped[date] = mapped_column("scheduledDate", Date)
    schedule_slot: Mapped[str | None] = mapped_column("scheduleSlot", String, nullable=True)
    status: Mapped[str] = mapped_column(String)
    confirmed_at: Mapped[datetime] = mapped_column("confirmedAt", DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
