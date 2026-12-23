"""Knowledge tables (src/database/entities/knowledge-*.entity.ts). Timestamps here are `timestamp without time zone`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.db import NodeText as Text


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column("tenantId", UUID(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(255))
    source_url: Mapped[str | None] = mapped_column("sourceUrl", String(500), nullable=True)
    version: Mapped[str] = mapped_column(String(50), server_default=text("'1.0'"))
    language: Mapped[str] = mapped_column(String(20), server_default=text("'hi'"))
    domain: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(100))
    role: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    district: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(50), server_default=text("'UPLOADED'"))
    effective_date: Mapped[datetime | None] = mapped_column("effectiveDate", DateTime(timezone=False), nullable=True)
    review_date: Mapped[datetime | None] = mapped_column("reviewDate", DateTime(timezone=False), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=False), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=False), server_default=func.now(), onupdate=func.now()
    )


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column("documentId", UUID(as_uuid=True))
    document_version: Mapped[str] = mapped_column("documentVersion", String(50), server_default=text("'1.0'"))
    content: Mapped[str] = mapped_column(Text)
    chunk_index: Mapped[int] = mapped_column("chunkIndex", Integer)
    language: Mapped[str] = mapped_column(String(20), server_default=text("'hi'"))
    domain: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(100))
    role: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    district: Mapped[str | None] = mapped_column(String(100), nullable=True)
    source: Mapped[str] = mapped_column(String(255))
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column("tenantId", UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=False), server_default=func.now())
