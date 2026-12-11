"""src/notifications/push-notifications.controller.ts — @Controller('mobile/push/devices'), AuthGuard."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.db import get_db
from app.core.errors import unauthorized
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import HostIdentity, require_identity
from app.modules.notifications.service import PushStore, push_notifications

router = APIRouter()


async def _mobile(request: Request) -> HostIdentity:
    identity = await require_identity(request)
    if identity.auth_type != "MOBILE" or not identity.mobile_user_id or not identity.tenant_id:
        raise unauthorized("Mobile authentication is required.")
    return identity


@router.post("/mobile/push/devices", status_code=201)
async def register(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _mobile(request)
    body = await read_body(request)
    token = body.get("token") if isinstance(body, dict) else None
    # body?.token || '' then .trim(): a truthy non-string token throws a TypeError (500) in the old code
    await push_notifications.register(PushStore(db), identity.tenant_id, identity.mobile_user_id or "", token or "")
    return JSONResponseJS({"registered": True}, 201)


@router.delete("/mobile/push/devices")
async def unregister(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _mobile(request)
    await push_notifications.unregister_all(PushStore(db), identity.tenant_id, identity.mobile_user_id or "")
    return JSONResponseJS({"unregistered": True})
