"""src/database/entities/clinical-escalation.entity.ts (table clinical_escalations). Attributes are declared in the
entity's order so row_json serialises them as TypeORM does."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class ClinicalEscalation(Base):
    __tablename__ = "clinical_escalations"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    turn_id: Mapped[uuid.UUID] = mapped_column("turnId", UUID(as_uuid=True))
    session_id: Mapped[uuid.UUID | None] = mapped_column("sessionId", UUID(as_uuid=True), nullable=True)
    subject_ref_hash: Mapped[str] = mapped_column("subjectRefHash", String(255))
    correlation_id: Mapped[str] = mapped_column("correlationId", String(255))
    tier: Mapped[str] = mapped_column(String(2))
    clinical_category: Mapped[str] = mapped_column("clinicalCategory", String(100))
    rule_id: Mapped[str] = mapped_column("ruleId", String(100))
    rule_version: Mapped[str | None] = mapped_column("ruleVersion", String(50), nullable=True)
    language: Mapped[str | None] = mapped_column(String(30), nullable=True)
    sanitized_input_text: Mapped[str | None] = mapped_column("sanitizedInputText", Text, nullable=True)
    patient_safe_response: Mapped[str | None] = mapped_column("patientSafeResponse", Text, nullable=True)
    original_patient_response: Mapped[str | None] = mapped_column("originalPatientResponse", Text, nullable=True)
    original_response_context: Mapped[dict[str, Any] | None] = mapped_column(
        "originalResponseContext", JSONB, nullable=True
    )
    response_review_decision: Mapped[str | None] = mapped_column("responseReviewDecision", String(30), nullable=True)
    corrected_patient_response: Mapped[str | None] = mapped_column("correctedPatientResponse", Text, nullable=True)
    response_reviewer_id: Mapped[str | None] = mapped_column("responseReviewerId", String(255), nullable=True)
    response_reviewed_at: Mapped[datetime | None] = mapped_column(
        "responseReviewedAt", DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(30), server_default=text("'OPEN'"))
    review_outcome: Mapped[str | None] = mapped_column("reviewOutcome", String(30), nullable=True)
    reviewer_id: Mapped[str | None] = mapped_column("reviewerId", String(255), nullable=True)
    reviewer_note: Mapped[str | None] = mapped_column("reviewerNote", Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column("reviewedAt", DateTime(timezone=True), nullable=True)
    teleconsultation_offered_at: Mapped[datetime | None] = mapped_column(
        "teleconsultationOfferedAt", DateTime(timezone=True), nullable=True
    )
    teleconsultation_requested_at: Mapped[datetime | None] = mapped_column(
        "teleconsultationRequestedAt", DateTime(timezone=True), nullable=True
    )
    clinical_conversation_closed_at: Mapped[datetime | None] = mapped_column(
        "clinicalConversationClosedAt", DateTime(timezone=True), nullable=True
    )
    clinical_conversation_closed_by: Mapped[str | None] = mapped_column(
        "clinicalConversationClosedBy", String(255), nullable=True
    )
    review_history: Mapped[list[dict[str, Any]]] = mapped_column(
        "reviewHistory", JSONB, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    # @UpdateDateColumn: TypeORM sets it on every save() and update()
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
