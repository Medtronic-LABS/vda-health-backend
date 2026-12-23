"""src/database/entities/conversation-turn.entity.ts (table conversation_turns)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column("sessionId", UUID(as_uuid=True))
    turn_number: Mapped[int] = mapped_column("turnNumber", Integer)
    correlation_id: Mapped[str] = mapped_column("correlationId", String(255))
    speaker: Mapped[str] = mapped_column(String(50))
    subject_ref: Mapped[str] = mapped_column("subjectRef", String(255))
    input_text: Mapped[str | None] = mapped_column("inputText", Text, nullable=True)
    output_text: Mapped[str | None] = mapped_column("outputText", Text, nullable=True)
    response_type: Mapped[str] = mapped_column("responseType", String(50))
    intent: Mapped[str | None] = mapped_column(String(100), nullable=True)
    selected_agent: Mapped[str | None] = mapped_column("selectedAgent", String(100), nullable=True)
    latency: Mapped[int] = mapped_column(Integer)
    safety_status: Mapped[str] = mapped_column("safetyStatus", String(50))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(50), server_default=text("'PROCESSING'"))
    idempotency_key: Mapped[str | None] = mapped_column("idempotencyKey", String(255), nullable=True)
    conversation_retention_granted: Mapped[bool] = mapped_column(
        "conversationRetentionGranted", Boolean, server_default=text("false")
    )
    processing_started_at: Mapped[datetime | None] = mapped_column(
        "processingStartedAt", DateTime(timezone=True), nullable=True
    )
    clinical_escalation_id: Mapped[uuid.UUID | None] = mapped_column(
        "clinicalEscalationId", UUID(as_uuid=True), nullable=True
    )
    report_id: Mapped[uuid.UUID | None] = mapped_column("reportId", UUID(as_uuid=True), nullable=True)
