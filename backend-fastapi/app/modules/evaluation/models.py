"""src/database/entities/rag-evaluation-trace.entity.ts (table rag_evaluation_traces, mapped as it exists)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, Integer, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class RagEvaluationTrace(Base):
    """Privacy-minimized, source-level trace for real RAG quality observation."""

    __tablename__ = "rag_evaluation_traces"
    # TypeORM's save() returns the generated id/createdAt/defaults
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012 - SQLAlchemy declarative attribute

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    query: Mapped[str] = mapped_column(Text)
    normalized_query: Mapped[str | None] = mapped_column("normalizedQuery", Text, nullable=True)
    intent: Mapped[str | None] = mapped_column(String, nullable=True)
    agent: Mapped[str | None] = mapped_column(String, nullable=True)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    domain: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_type: Mapped[str | None] = mapped_column("providerType", String, nullable=True)
    retrieved_chunk_count: Mapped[int] = mapped_column("retrievedChunkCount", Integer, server_default=text("0"))
    retrieval_latency_ms: Mapped[int] = mapped_column("retrievalLatencyMs", Integer, server_default=text("0"))
    sources: Mapped[Any] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    chunks: Mapped[Any] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    context_precision: Mapped[float | None] = mapped_column("contextPrecision", Float, nullable=True)
    context_recall: Mapped[float | None] = mapped_column("contextRecall", Float, nullable=True)
    faithfulness: Mapped[float | None] = mapped_column(Float, nullable=True)
    answer_relevancy: Mapped[float | None] = mapped_column("answerRelevancy", Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())


# entity property (TS name) -> ORM attribute
ENTITY_FIELDS: dict[str, str] = {
    "id": "id",
    "tenantId": "tenant_id",
    "query": "query",
    "normalizedQuery": "normalized_query",
    "intent": "intent",
    "agent": "agent",
    "language": "language",
    "domain": "domain",
    "state": "state",
    "providerType": "provider_type",
    "retrievedChunkCount": "retrieved_chunk_count",
    "retrievalLatencyMs": "retrieval_latency_ms",
    "sources": "sources",
    "chunks": "chunks",
    "response": "response",
    "contextPrecision": "context_precision",
    "contextRecall": "context_recall",
    "faithfulness": "faithfulness",
    "answerRelevancy": "answer_relevancy",
    "createdAt": "created_at",
}
