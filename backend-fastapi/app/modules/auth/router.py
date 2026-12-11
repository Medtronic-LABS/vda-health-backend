"""Routes from src/auth/mobile-auth.controller.ts and src/auth/dev-auth.controller.ts.

Order inside each route follows NestJS: guards -> (interceptors) -> validation pipe -> handler.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body import read_body
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import forbidden, unauthorized
from app.core.jsjson import JSONResponseJS
from app.core.security.guards import rate_limit
from app.core.security.identity import HostIdentity, require_identity
from app.core.validation import validate_body
from app.modules.auth import service
from app.modules.auth.dto import (
    MobileLoginDto,
    MobileRefreshDto,
    MobileRotateDto,
    MobileSignupDto,
    UpdateMobileProfileDto,
)

router = APIRouter()


def _mobile_identity(identity: HostIdentity) -> HostIdentity:
    if identity.auth_type != "MOBILE" or not identity.mobile_user_id:
        raise unauthorized("Mobile authentication is required.")
    return identity


@router.post("/auth/signup", status_code=201)
async def signup(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    await rate_limit(request)
    dto = validate_body(MobileSignupDto, await read_body(request))
    return JSONResponseJS(await service.signup(db, dto), status_code=201)


@router.post("/auth/login", status_code=201)
async def login(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    await rate_limit(request)
    dto = validate_body(MobileLoginDto, await read_body(request))
    return JSONResponseJS(await service.login(db, dto), status_code=201)


@router.post("/auth/refresh", status_code=200)
async def refresh(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    dto = validate_body(MobileRotateDto, await read_body(request))
    return JSONResponseJS(await service.refresh(db, dto["refreshToken"], dto["nextRefreshToken"]))


@router.post("/auth/logout", status_code=200)
async def logout(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    dto = validate_body(MobileRefreshDto, await read_body(request))
    await service.logout(db, dto["refreshToken"])
    return JSONResponseJS({"success": True})


@router.get("/auth/profile")
async def profile(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = _mobile_identity(await require_identity(request))
    return JSONResponseJS(await service.get_profile(db, identity.mobile_user_id or "", identity.tenant_id))


@router.put("/auth/profile")
async def update_profile(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    dto = validate_body(UpdateMobileProfileDto, await read_body(request))
    identity = _mobile_identity(identity)
    return JSONResponseJS(await service.update_profile(db, identity.mobile_user_id or "", identity.tenant_id, dto))


# ---- staff (dev) auth: src/auth/dev-auth.controller.ts ------------------------------------------------

ADMIN_ACCOUNTS: list[dict[str, Any]] = [
    {
        "identifiers": ["admin", "admin@vdahealth.org"],
        "role": "ADMIN",
        "roleLabel": "System Administrator",
        "displayName": "VDA System Administrator",
        "email": "admin@vdahealth.org",
        "tokenSuffix": "admin",
    },
    {
        "identifiers": ["doctor", "medical", "doctor@vdahealth.org"],
        "role": "MEDICAL_OFFICER",
        "roleLabel": "Medical Officer (Prescription Reviewer)",
        "displayName": "Dr. Ananya Sharma (CHO / Medical Officer)",
        "email": "doctor@vdahealth.org",
        "tokenSuffix": "medical-officer",
    },
]


def _js_str(value: Any) -> str:
    """String(body?.x || '')"""
    if not value:
        return ""
    if value is True:
        return "true"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list | dict):
        return "[object Object]" if isinstance(value, dict) else ",".join(_js_str(v) for v in value)
    return str(value)


@router.post("/dev/auth/admin-login", status_code=201)
async def admin_login(request: Request) -> JSONResponseJS:
    settings = get_settings()
    if not settings.dev_auth_enabled:
        raise forbidden("Admin authentication is disabled.")
    body = await read_body(request)
    body = body if isinstance(body, dict) else {}
    normalized = _js_str(body.get("identifier")).strip().lower()
    password = _js_str(body.get("password"))
    matched = next((a for a in ADMIN_ACCOUNTS if normalized in a["identifiers"]), None)
    if matched is None:
        raise unauthorized("Invalid User ID or Password.")
    # Read straight from process.env in the old code (not through ConfigService).
    env_password = os.environ.get(
        "VDA_ADMIN_PASSWORD" if matched["role"] == "ADMIN" else "VDA_DOCTOR_PASSWORD"
    ) or settings.get("VDA_ADMIN_PASSWORD" if matched["role"] == "ADMIN" else "VDA_DOCTOR_PASSWORD")
    if env_password and env_password != password:
        raise unauthorized("Invalid User ID or Password.")
    if not password.strip():
        raise unauthorized("Invalid User ID or Password.")
    base = settings.dev_auth_token or "dev-token"
    return JSONResponseJS(
        {
            "token": f"{base}:{matched['tokenSuffix']}",
            "user": {
                "id": matched["email"],
                "role": matched["role"],
                "roleLabel": matched["roleLabel"],
                "displayName": matched["displayName"],
                "email": matched["email"],
            },
        },
        status_code=201,
    )


def _is_local_request(request: Request) -> bool:
    remote = request.client.host if request.client else ""
    loopback_addr = remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
    host = (request.url.hostname or "").lower()
    return loopback_addr and host in ("localhost", "127.0.0.1", "::1")


@router.get("/dev/auth/token")
async def dev_token(request: Request) -> JSONResponseJS:
    settings = get_settings()
    if settings.node_env != "development" or not settings.dev_auth_enabled or not _is_local_request(request):
        raise forbidden("Development authentication is disabled.")
    token = settings.dev_auth_token
    if not token:
        raise forbidden("No development token configured.")
    return JSONResponseJS({"token": token})
