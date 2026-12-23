"""src/database/entities/prescription.entity.ts and medical-report.entity.ts (columns in entity order).

`sourceFile` (and the report's `extractedText`) are `select: false` in TypeORM: they are deferred here and loaded
only where the old code adds them to the query.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class Prescription(Base):
    __tablename__ = "prescriptions"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    patient_ref: Mapped[str] = mapped_column("patientRef", String)
    session_id: Mapped[uuid.UUID | None] = mapped_column("sessionId", UUID(as_uuid=True), nullable=True)
    prescription_id: Mapped[str] = mapped_column("prescriptionId", String)
    prescription_date: Mapped[datetime | None] = mapped_column(
        "prescriptionDate", DateTime(timezone=False), nullable=True
    )
    prescriber_name: Mapped[str | None] = mapped_column("prescriberName", String, nullable=True)
    source_document_id: Mapped[str] = mapped_column("sourceDocumentId", String)
    filename: Mapped[str] = mapped_column(String)
    source_mime_type: Mapped[str | None] = mapped_column("sourceMimeType", String(120), nullable=True)
    source_file: Mapped[bytes | None] = deferred(mapped_column("sourceFile", LargeBinary, nullable=True))
    checksum: Mapped[str] = mapped_column(String)
    extracted_text: Mapped[str] = mapped_column("extractedText", Text)
    medications: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    investigations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    verified_medications: Mapped[list[dict[str, Any]] | None] = mapped_column(
        "verifiedMedications", JSONB, nullable=True
    )
    verified_investigations: Mapped[list[dict[str, Any]] | None] = mapped_column(
        "verifiedInvestigations", JSONB, nullable=True
    )
    extraction_status: Mapped[str] = mapped_column("extractionStatus", String, server_default=text("'REVIEW_REQUIRED'"))
    verification_status: Mapped[str] = mapped_column(
        "verificationStatus", String(32), server_default=text("'UNVERIFIED'")
    )
    verified_by: Mapped[str | None] = mapped_column("verifiedBy", String(160), nullable=True)
    verifier_role: Mapped[str | None] = mapped_column("verifierRole", String(16), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column("verifiedAt", DateTime(timezone=True), nullable=True)
    verification_note: Mapped[str | None] = mapped_column("verificationNote", Text, nullable=True)
    patient_review_reason: Mapped[str | None] = mapped_column("patientReviewReason", Text, nullable=True)
    plan_revision: Mapped[int] = mapped_column("planRevision", Integer, server_default=text("1"))
    supersedes_prescription_id: Mapped[uuid.UUID | None] = mapped_column(
        "supersedesPrescriptionId", UUID(as_uuid=True), nullable=True
    )
    active_plan: Mapped[bool] = mapped_column("activePlan", Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MedicalReport(Base):
    __tablename__ = "medical_reports"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    patient_ref: Mapped[str] = mapped_column("patientRef", String)
    consent_artifact_id: Mapped[uuid.UUID] = mapped_column("consentArtifactId", UUID(as_uuid=True))
    upload_consent_at: Mapped[datetime] = mapped_column("uploadConsentAt", DateTime(timezone=True))
    filename: Mapped[str] = mapped_column(String(160))
    mime_type: Mapped[str] = mapped_column("mimeType", String(32))
    checksum: Mapped[str] = mapped_column(String(64))
    source_file: Mapped[bytes] = deferred(mapped_column("sourceFile", LargeBinary))
    extracted_text: Mapped[str | None] = deferred(mapped_column("extractedText", Text, nullable=True))
    extracted_facts: Mapped[dict[str, Any]] = mapped_column("extractedFacts", JSONB, server_default=text("'{}'::jsonb"))
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_status: Mapped[str] = mapped_column("extractionStatus", String(24))
    category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_current: Mapped[bool] = mapped_column("isCurrent", Boolean, server_default=text("true"))
    replacement_of: Mapped[uuid.UUID | None] = mapped_column("replacementOf", UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
