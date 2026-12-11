"""Government schemes, ported from src/schemes/scheme.service.ts and src/database/entities/scheme.entity.ts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, func, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, row_json
from app.core.db import NodeString as String
from app.core.db import NodeText as Text
from app.core.errors import bad_request, not_found
from app.modules.knowledge.models import KnowledgeDocument


class Scheme(Base):
    __tablename__ = "schemes"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    scheme_id: Mapped[str] = mapped_column("schemeId", String)
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    geography_scope: Mapped[str] = mapped_column("geographyScope", String)
    state: Mapped[str | None] = mapped_column(String, nullable=True)
    eligibility_criteria: Mapped[str | None] = mapped_column("eligibilityCriteria", Text, nullable=True)
    benefits_description: Mapped[str | None] = mapped_column("benefitsDescription", Text, nullable=True)
    coverage_information: Mapped[str | None] = mapped_column("coverageInformation", Text, nullable=True)
    required_documents: Mapped[list[str] | None] = mapped_column("requiredDocuments", JSONB, nullable=True)
    application_process: Mapped[str | None] = mapped_column("applicationProcess", Text, nullable=True)
    official_url: Mapped[str | None] = mapped_column("officialUrl", String, nullable=True)
    helpline: Mapped[str | None] = mapped_column(String, nullable=True)
    source_document_id: Mapped[uuid.UUID] = mapped_column("sourceDocumentId", UUID(as_uuid=True))
    source_version: Mapped[str | None] = mapped_column("sourceVersion", String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


_COLUMNS = {c.columns[0].name: c.key for c in Scheme.__mapper__.column_attrs}
_INPUT = (
    "schemeId",
    "name",
    "description",
    "geographyScope",
    "state",
    "eligibilityCriteria",
    "benefitsDescription",
    "coverageInformation",
    "requiredDocuments",
    "applicationProcess",
    "officialUrl",
    "helpline",
    "sourceDocumentId",
    "sourceVersion",
    "active",
)


async def list_schemes(
    db: AsyncSession, tenant_id: str, state: str | None = None, scope: str | None = None, query: str | None = None
) -> list[Scheme]:
    q = select(Scheme).where(Scheme.tenant_id == uuid.UUID(tenant_id), Scheme.active.is_(True))
    if state:
        q = q.where(or_(Scheme.geography_scope == "NATIONAL", func.lower(Scheme.state) == func.lower(state)))
    if scope:
        q = q.where(Scheme.geography_scope == scope)
    if query:
        q = q.where(func.lower(Scheme.name).like(func.lower(f"%{query}%")))
    return list((await db.execute(q.order_by(Scheme.geography_scope.asc(), Scheme.name.asc()))).scalars())


async def upsert(db: AsyncSession, tenant_id: str, data: Any) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    if data.get("geographyScope") == "NATIONAL" and data.get("state"):
        raise bad_request("A national scheme must not have a state.")
    if data.get("geographyScope") == "STATE" and not data.get("state"):
        raise bad_request("A state scheme requires an authoritative state.")
    tid = uuid.UUID(tenant_id)
    doc_q = select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == tid)
    if data.get("sourceDocumentId") is not None:  # TypeORM drops an undefined where-key (then any document matches)
        doc_q = doc_q.where(KnowledgeDocument.id == uuid.UUID(str(data["sourceDocumentId"])))
    doc = (await db.execute(doc_q.limit(1))).scalar_one_or_none()
    if doc is None or doc.status != "ACTIVE":
        raise bad_request("SCHEME_SOURCE_DOCUMENT_MUST_BE_ACTIVE")
    existing = None
    if data.get("schemeId") is not None:
        existing = (
            await db.execute(select(Scheme).where(Scheme.tenant_id == tid, Scheme.scheme_id == data["schemeId"]))
        ).scalar_one_or_none()
    scheme = existing or Scheme(tenant_id=tid)
    if existing is None:
        db.add(scheme)
    extra = {}
    for key, value in data.items():
        attr = _COLUMNS.get(key)
        if attr is None or key in ("id", "createdAt", "updatedAt"):
            extra[key] = value
            continue
        setattr(scheme, attr, uuid.UUID(str(value)) if key in ("sourceDocumentId", "tenantId") and value else value)
    await db.commit()
    await db.refresh(scheme)
    return {**row_json(scheme), **extra}


async def eligibility(db: AsyncSession, tenant_id: str, scheme_id: str) -> tuple[Scheme, dict[str, Any]]:
    scheme = (
        await db.execute(
            select(Scheme).where(
                Scheme.tenant_id == uuid.UUID(tenant_id), Scheme.scheme_id == scheme_id, Scheme.active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if scheme is None:
        raise not_found("SCHEME_NOT_FOUND", code="SCHEME_NOT_FOUND")
    return scheme, {
        "status": "ELIGIBILITY_CHECK_REQUIRED",
        "scheme": row_json(scheme),
        "message": "Eligibility has not been verified. Please use the official route or assistance "
        "described by the source.",
    }
