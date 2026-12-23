"""Knowledge document lifecycle. Ported from src/knowledge/services/knowledge-admin.service.ts.

UPLOADED -> PROCESSING -> REVIEW_REQUIRED -> APPROVED -> ACTIVE (publish) -> SUPERSEDED; FAILED on ingestion errors.
Responses reproduce the TypeORM entities the old service returns, including its quirks (Q24).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import row_json, sessionmaker
from app.core.errors import HttpError, bad_request, conflict, not_found
from app.core.jsjson import UNDEFINED, _js_number, js_iso, js_parse_date, to_local_naive
from app.core.jstext import js_str
from app.core.upload import UploadedFile
from app.integrations.embeddings import local_embeddings
from app.modules.audit.service import log_event
from app.modules.knowledge.chunker import chunk_document
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.parser import parse_document

logger = logging.getLogger("KnowledgeAdminService")

# Entity attribute -> JSON name for the columns a request may set.
_COLUMNS = {
    "tenantId": "tenant_id",
    "title": "title",
    "description": "description",
    "source": "source",
    "sourceUrl": "source_url",
    "version": "version",
    "language": "language",
    "domain": "domain",
    "category": "category",
    "role": "role",
    "state": "state",
    "district": "district",
    "effectiveDate": "effective_date",
    "reviewDate": "review_date",
    "metadata": "metadata_",
}
_DATE_COLUMNS = {"effectiveDate", "reviewDate"}


def _or(value: Any, default: Any) -> Any:
    """`value || default` for JSON-shaped values."""
    return value if value not in (None, "", 0, False) else default


def _js_date(value: Any) -> datetime:
    """new Date(value) written to a `timestamp` column; an Invalid Date makes the INSERT fail (500), as before."""
    parsed = js_parse_date(js_str(value))
    if parsed is None:
        raise ValueError(f'invalid input syntax for type timestamp: "{js_str(value)}"')
    return to_local_naive(parsed)


async def _audit(tenant_id: str, actor: str, action: str, entity_id: str, details: dict[str, Any]) -> None:
    async with sessionmaker()() as audit_db:
        await log_event(
            audit_db,
            tenant_id=tenant_id,
            subject_abha_ref="system_admin",
            acting_principal=actor,
            correlation_id="admin-action",
            action=action,
            entity_name="knowledge_document",
            entity_id=entity_id,
            details=details,
        )


async def _find(db: AsyncSession, doc_id: str, tenant_id: str) -> KnowledgeDocument:
    doc = (
        await db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == uuid.UUID(doc_id), KnowledgeDocument.tenant_id == uuid.UUID(tenant_id)
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise not_found("Document not found")
    return doc


async def create_document(
    db: AsyncSession, dto: dict[str, Any], file: UploadedFile | None, tenant_id: str, actor: str = "admin"
) -> dict[str, Any]:
    if not tenant_id:
        raise bad_request("Authenticated tenant is required.")
    parsed_content = dto.get("description") or ""
    checksum = dto.get("checksum") or None
    if file is not None:
        parsed = parse_document(file.buffer, file.originalname, file.mimetype)
        parsed_content = parsed["content"]
        checksum = parsed["checksum"]
        dto["title"] = dto.get("title") or parsed["title"]
    tid = uuid.UUID(tenant_id)
    if checksum:
        existing = (
            await db.execute(
                select(KnowledgeDocument.id).where(
                    KnowledgeDocument.checksum == checksum, KnowledgeDocument.tenant_id == tid
                )
            )
        ).first()
        if existing:
            raise conflict("An identical knowledge document already exists.")
    base_meta = dto.get("metadata") or {}
    metadata = {
        **(base_meta if isinstance(base_meta, dict) else {}),
        "contentSnippet": js_str(parsed_content)[:200],
        "rawContent": parsed_content,
    }
    values: dict[str, Any] = {
        "tenantId": tenant_id,
        "title": _or(dto.get("title"), "Untitled Document"),
        "description": _or(dto.get("description"), None),
        "source": _or(dto.get("source"), "Admin Upload"),
        "sourceUrl": _or(dto.get("sourceUrl"), None),
        "version": _or(dto.get("version"), "unspecified"),
        "language": _or(dto.get("language"), "hi"),
        "domain": _or(dto.get("domain"), "clinical"),
        "category": _or(dto.get("category"), "general_education"),
        "role": _or(dto.get("role"), None),
        "state": _or(dto.get("state"), None),
        "district": _or(dto.get("district"), None),
        "status": "UPLOADED",
        "effectiveDate": _js_date(dto["effectiveDate"]) if dto.get("effectiveDate") else None,
        "reviewDate": _js_date(dto["reviewDate"]) if dto.get("reviewDate") else None,
        "checksum": checksum,
        "metadata": metadata,
    }
    doc = KnowledgeDocument(
        tenant_id=tid,
        title=values["title"],
        description=values["description"],
        source=values["source"],
        source_url=values["sourceUrl"],
        version=values["version"],
        language=values["language"],
        domain=values["domain"],
        category=values["category"],
        role=values["role"],
        state=values["state"],
        district=values["district"],
        status="UPLOADED",
        effective_date=values["effectiveDate"],
        review_date=values["reviewDate"],
        checksum=checksum,
        metadata_=metadata,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc, ["id", "created_at", "updated_at"])
    # TypeORM's save() returns this object: create() order, then id/createdAt/updatedAt; status stays UPLOADED even
    # though processing below moves the stored row on (Q24).
    saved = {
        **{k: (js_iso(v) if isinstance(v, datetime) else v) for k, v in values.items()},
        "id": str(doc.id),
        "createdAt": js_iso(doc.created_at),
        "updatedAt": js_iso(doc.updated_at),
    }
    if parsed_content:
        await process_document(db, str(doc.id), parsed_content, tenant_id, actor)
    await _audit(
        tenant_id,
        actor,
        "knowledge_document_uploaded",
        str(doc.id),
        {"title": saved["title"], "domain": saved["domain"]},
    )
    return saved


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(_js_number(v) for v in vector) + "]"


async def process_document(
    db: AsyncSession, doc_id: str, raw_content: str | None = None, tenant_id: str | None = None, actor: str = "admin"
) -> dict[str, Any]:
    doc = await _find(db, doc_id, tenant_id or "")
    doc.status = "PROCESSING"
    await db.commit()
    await db.refresh(doc)
    try:
        meta = doc.metadata_ or {}
        content = (
            raw_content or (meta["rawContent"] if isinstance(meta.get("rawContent"), str) else doc.description) or ""
        )
        doc_view = {**row_json(doc), "content": content}
        payloads = chunk_document(doc_view, get_settings().knowledge_max_chunk_length)
        if not payloads:
            raise bad_request("Document contains no indexable text.")
        await db.execute(text('DELETE FROM knowledge_chunks WHERE "documentId" = :d'), {"d": doc.id})
        created = 0
        for p in payloads:
            chunk = KnowledgeChunk(
                document_id=doc.id,
                tenant_id=doc.tenant_id,
                document_version=doc.version,
                content=p["content"],
                chunk_index=p["chunkIndex"],
                language=p["language"],
                domain=p["domain"],
                category=p["category"],
                role=p["role"],
                state=p["state"],
                district=p["district"],
                source=p["source"],
                metadata_=p["metadata"],
            )
            db.add(chunk)
            await db.commit()
            created += 1
            vector = await local_embeddings.generate_embedding(p["content"])
            await db.execute(
                text(
                    'INSERT INTO knowledge_embeddings ("chunkId", "embedding", "embeddingModel", "embeddingDimension") '
                    "VALUES (:c, CAST(:v AS vector), :m, :d)"
                ),
                {"c": chunk.id, "v": _vector_literal(vector), "m": "all-MiniLM-L6-v2", "d": 384},
            )
            await db.commit()
        doc.status = "REVIEW_REQUIRED"
        await db.commit()
        await db.refresh(doc)
        await _audit(
            str(doc.tenant_id), actor, "knowledge_document_processed", str(doc.id), {"chunks_created": created}
        )
        return row_json(doc)
    except Exception as err:  # the old catch-all: mark FAILED and report as a 400
        await db.rollback()
        doc = await _find(db, doc_id, tenant_id or "")
        doc.status = "FAILED"
        await db.commit()
        message = err.message if isinstance(err, HttpError) else str(err)  # JS Error.message
        logger.error("Document processing failed for %s: %s", doc_id, message)
        raise bad_request(f"Ingestion failed: {message}") from None


async def _transition(
    db: AsyncSession,
    doc_id: str,
    tenant_id: str,
    actor: str,
    allowed: tuple[str, ...],
    target: str,
    error: str,
    action: str,
    details: dict[str, Any],
    new_version_id: Any = None,
) -> dict[str, Any]:
    doc = await _find(db, doc_id, tenant_id)
    if doc.status not in allowed:
        raise bad_request(error)
    doc.status = target
    if new_version_id:
        doc.metadata_ = {**(doc.metadata_ or {}), "supersededBy": new_version_id}
    await db.commit()
    await db.refresh(doc, ["updated_at"])
    await _audit(tenant_id, actor, action, str(doc.id), details)
    return row_json(doc)


async def approve_document(db: AsyncSession, doc_id: str, tenant_id: str, actor: str = "admin") -> dict[str, Any]:
    return await _transition(
        db,
        doc_id,
        tenant_id,
        actor,
        ("REVIEW_REQUIRED",),
        "APPROVED",
        "Only processed documents can be approved.",
        "knowledge_document_approved",
        {"status": "APPROVED"},
    )


async def publish_document(db: AsyncSession, doc_id: str, tenant_id: str, actor: str = "admin") -> dict[str, Any]:
    return await _transition(
        db,
        doc_id,
        tenant_id,
        actor,
        ("APPROVED",),
        "ACTIVE",
        "Only approved documents can be published.",
        "knowledge_document_published",
        {"status": "PUBLISHED"},
    )


async def supersede_document(
    db: AsyncSession, doc_id: str, tenant_id: str, new_version_id: Any = None, actor: str = "admin"
) -> dict[str, Any]:
    details: dict[str, Any] = {"status": "SUPERSEDED"}
    if new_version_id is not None:
        details["newVersionId"] = new_version_id
    return await _transition(
        db,
        doc_id,
        tenant_id,
        actor,
        ("PUBLISHED", "ACTIVE", "APPROVED"),
        "SUPERSEDED",
        "Only approved or published documents can be superseded.",
        "knowledge_document_superseded",
        details,
        new_version_id,
    )


async def find_all(db: AsyncSession, tenant_id: str, domain: str | None, status: str | None) -> list[dict[str, Any]]:
    q = select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == uuid.UUID(tenant_id))
    if domain:
        q = q.where(KnowledgeDocument.domain == domain)
    if status:
        q = q.where(KnowledgeDocument.status == status)
    return [row_json(d) for d in (await db.execute(q.order_by(KnowledgeDocument.created_at.desc()))).scalars()]


_FIND_ONE_SQL = text(
    """
    SELECT d.id AS d_id, c.id AS c_id, c."documentId", c."tenantId" AS c_tenant, c."documentVersion", c.content,
           c."chunkIndex", c.language, c.domain, c.category, c.role, c.state, c.district, c.source,
           c.metadata AS c_metadata, c."createdAt" AS c_created,
           e.id AS e_id, e."chunkId", e.embedding::text AS e_vector, e."embeddingModel", e."embeddingDimension",
           e."createdAt" AS e_created
    FROM knowledge_documents d
    LEFT JOIN knowledge_chunks c ON c."documentId" = d.id
    LEFT JOIN knowledge_embeddings e ON e."chunkId" = c.id
    WHERE ((d.id = :id) AND (d."tenantId" = :tenant))
    """
)


def _str(v: Any) -> str | None:
    return str(v) if v is not None else None


async def find_one(db: AsyncSession, doc_id: str, tenant_id: str) -> dict[str, Any]:
    """findOne({ relations: { chunks: { embedding: true } } }): one LEFT JOIN query; chunks in row order."""
    doc = await _find(db, doc_id, tenant_id)
    rows = (await db.execute(_FIND_ONE_SQL, {"id": doc.id, "tenant": doc.tenant_id})).mappings().all()
    chunks: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["c_id"] is None or str(r["c_id"]) in chunks:
            continue
        chunk: dict[str, Any] = {
            "id": str(r["c_id"]),
            "documentId": _str(r["documentId"]),
            "tenantId": _str(r["c_tenant"]),
            "documentVersion": r["documentVersion"],
            "content": r["content"],
            "chunkIndex": r["chunkIndex"],
            "language": r["language"],
            "domain": r["domain"],
            "category": r["category"],
            "role": r["role"],
            "state": r["state"],
            "district": r["district"],
            "source": r["source"],
            "metadata": r["c_metadata"],
            "createdAt": js_iso(r["c_created"]),
            "embedding": UNDEFINED,
        }
        if r["e_id"] is not None:
            chunk["embedding"] = {
                "id": str(r["e_id"]),
                "chunkId": str(r["chunkId"]),
                "embedding": [float(x) for x in json.loads(r["e_vector"])],
                "embeddingModel": r["embeddingModel"],
                "embeddingDimension": r["embeddingDimension"],
                "createdAt": js_iso(r["e_created"]),
            }
        chunks[chunk["id"]] = chunk
    return {**row_json(doc), "chunks": list(chunks.values())}


async def update_document(db: AsyncSession, doc_id: str, tenant_id: str, dto: dict[str, Any]) -> dict[str, Any]:
    """Object.assign(entity, dto) then save(): every request key is echoed (unknown ones too, Q24); only entity
    columns are written."""
    loaded = await find_one(db, doc_id, tenant_id)
    for key in ("id", "checksum", "status", "createdAt", "updatedAt", "chunks"):
        dto.pop(key, None)
    doc = await _find(db, doc_id, tenant_id)
    for key, value in dto.items():
        attr = _COLUMNS.get(key)
        if attr is None:
            continue
        if key in _DATE_COLUMNS and value is not None:
            value = _js_date(value)
        elif key == "tenantId" and isinstance(value, str):
            value = uuid.UUID(value)
        elif isinstance(value, int | float) and not isinstance(value, bool) and attr not in ("metadata_",):
            value = js_str(value)
        setattr(doc, attr, value)
    await db.commit()
    await db.refresh(doc, ["updated_at"])
    out = {**loaded, **dto}
    out["updatedAt"] = js_iso(doc.updated_at)
    return out


async def delete_document(db: AsyncSession, doc_id: str, tenant_id: str) -> None:
    await find_one(db, doc_id, tenant_id)
    await db.execute(text("DELETE FROM knowledge_documents WHERE id = :id"), {"id": uuid.UUID(doc_id)})
    await db.commit()


async def reindex_all(db: AsyncSession, tenant_id: str, actor: str = "admin") -> dict[str, int]:
    docs = (
        await db.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.status).where(
                KnowledgeDocument.tenant_id == uuid.UUID(tenant_id)
            )
        )
    ).all()
    count = 0
    for doc_id, status in docs:
        if status in ("PUBLISHED", "APPROVED"):
            await process_document(db, str(doc_id), None, tenant_id, actor)
            count += 1
    return {"reindexedCount": count}
