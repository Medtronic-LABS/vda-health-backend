"""src/knowledge/controllers/admin-knowledge.controller.ts — @Controller('admin/knowledge'), AuthGuard only."""

from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.db import get_db
from app.core.errors import bad_request
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import require_identity
from app.core.upload import read_upload
from app.core.validation import js_number
from app.modules.knowledge import admin

router = APIRouter()
BASE = "/admin/knowledge"


@router.post(BASE + "/documents", status_code=201)
async def create_document(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    dto, file = await read_upload(request, max_bytes=None)  # FileInterceptor('file') with no size limit
    if isinstance(dto.get("metadata"), str):
        try:
            dto["metadata"] = json.loads(dto["metadata"])
        except ValueError:
            raise bad_request("metadata must be valid JSON.") from None
    body = await admin.create_document(db, dto, file, identity.tenant_id, identity.external_id)
    return JSONResponseJS(body, 201)


@router.get(BASE + "/documents")
async def list_documents(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    q = request.query_params
    return JSONResponseJS(
        await admin.find_all(db, identity.tenant_id, q.get("domain") or None, q.get("status") or None)
    )


@router.get(BASE + "/documents/{doc_id}")
async def get_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await admin.find_one(db, doc_id, identity.tenant_id))


@router.patch(BASE + "/documents/{doc_id}")
async def update_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    body = await read_body(request)
    dto: dict[str, Any] = body if isinstance(body, dict) else {}
    return JSONResponseJS(await admin.update_document(db, doc_id, identity.tenant_id, dto))


@router.delete(BASE + "/documents/{doc_id}")
async def delete_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    await admin.delete_document(db, doc_id, identity.tenant_id)
    return JSONResponseJS({"status": "DELETED", "id": doc_id})


@router.post(BASE + "/documents/{doc_id}/process", status_code=201)
async def process_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await admin.process_document(db, doc_id, None, identity.tenant_id, identity.external_id), 201)


@router.post(BASE + "/documents/{doc_id}/approve", status_code=201)
async def approve_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await admin.approve_document(db, doc_id, identity.tenant_id, identity.external_id), 201)


@router.post(BASE + "/documents/{doc_id}/publish", status_code=201)
async def publish_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await admin.publish_document(db, doc_id, identity.tenant_id, identity.external_id), 201)


@router.post(BASE + "/documents/{doc_id}/supersede", status_code=201)
async def supersede_document(doc_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    body = await read_body(request)
    new_version_id = body.get("newVersionId") if isinstance(body, dict) else None
    return JSONResponseJS(
        await admin.supersede_document(db, doc_id, identity.tenant_id, new_version_id, identity.external_id), 201
    )


@router.post(BASE + "/reindex", status_code=201)
async def reindex(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(await admin.reindex_all(db, identity.tenant_id, identity.external_id), 201)


def _parse_int(value: str | None) -> float:
    """parseInt(limit, 10): leading optional sign and digits; NaN otherwise."""
    import re

    m = re.match(r"^[\t\n\x0b\x0c\r  ﻿]*([+-]?\d+)", value or "")
    return int(m.group(1)) if m else math.nan


@router.get(BASE + "/search")
async def search(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    from app.modules.knowledge.retrieval import retrieve

    q = request.query_params
    raw_min = q.get("minRelevanceScore")
    min_score = js_number(raw_min) if raw_min else None
    if min_score is not None and (
        not isinstance(min_score, int | float) or not math.isfinite(min_score) or min_score < 0 or min_score > 1
    ):
        raise bad_request("minRelevanceScore must be a number between 0 and 1.")
    limit = q.get("limit")
    result = await retrieve(
        db,
        q.get("query"),  # undefined when absent, as in the old controller
        tenant_id=identity.tenant_id,
        domain=q.get("domain"),
        language=q.get("language"),
        max_results=_parse_int(limit) if limit else 5,
        min_relevance_score=min_score,
    )
    return JSONResponseJS(result)
