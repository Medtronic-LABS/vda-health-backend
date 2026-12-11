"""src/evaluation/rag-evaluation.controller.ts (AuthGuard only, as in the old code)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.jsjson import JSONResponseJS, to_jsonable
from app.core.security.identity import require_identity
from app.modules.evaluation.service import RagEvaluationService

router = APIRouter()


@router.get("/admin/evaluation/rag-quality")
async def dashboard(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(to_jsonable(await RagEvaluationService(db).dashboard(identity.tenant_id)))


@router.get("/admin/evaluation/dashboard-summary")
async def summary(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(to_jsonable(await RagEvaluationService(db).admin_summary(identity.tenant_id)))


@router.post("/admin/evaluation/rag-quality/run-controlled", status_code=201)
async def run_controlled(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    return JSONResponseJS(to_jsonable(await RagEvaluationService(db).run_controlled(identity.tenant_id)), 201)
