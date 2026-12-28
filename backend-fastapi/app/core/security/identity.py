"""Identity and tokens.

Ported from:
  src/auth/host-identity.context.ts        HostIdentity
  src/auth/mock-host-identity.service.ts   validate_token(): mobile JWT or static dev token
  src/auth/mobile-auth-token.service.ts    issue_mobile_token() / validate_mobile_token()
  src/auth/auth.guard.ts                   require_identity()

Tokens are interchangeable with the old backend: HS256 with MOBILE_AUTH_JWT_SECRET, payload
{sub, typ: "mobile", tenant, sid?, iat, exp}, header {"alg":"HS256","typ":"JWT"} in that order.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import jwt
from fastapi import Request
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import sessionmaker
from app.core.errors import HttpError, unauthorized
from app.core.jsjson import js_iso

WorkerRole = Literal["ASHA", "ANM", "CHO"]


@dataclass
class HostIdentity:
    partner_id: str
    tenant_id: str
    external_id: str
    scopes: list[str] = field(default_factory=list)
    subject_abha_ref: str | None = None
    auth_type: Literal["DEV", "MOBILE"] | None = None
    worker_role: str | None = None
    mobile_user_id: str | None = None
    preferred_language: str | None = None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_jwt(payload: dict[str, Any], secret: str) -> str:
    """jsonwebtoken.sign(payload, secret) with HS256: same header order and compact JSON."""
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    signing_input = f"{header}.{body}".encode()
    signature = _b64url(hmac.new(secret.encode(), signing_input, hashlib.sha256).digest())
    return f"{header}.{body}.{signature}"


def issue_mobile_token(user_id: str, tenant_id: str, session_id: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    expires_in = settings.mobile_auth_token_ttl_seconds
    now_ms = time.time() * 1000
    iat = math.floor(now_ms / 1000)
    payload: dict[str, Any] = {"sub": user_id, "typ": "mobile", "tenant": tenant_id}
    if session_id:
        payload["sid"] = session_id
    payload["iat"] = iat
    payload["exp"] = iat + expires_in
    token = sign_jwt(payload, settings.mobile_auth_jwt_secret)
    expires_at = datetime.fromtimestamp((now_ms + expires_in * 1000) / 1000, tz=UTC)
    return {"token": token, "expiresAt": js_iso(expires_at), "expiresInSeconds": expires_in}


def _pg_uuid(value: Any) -> uuid.UUID:
    """Same failure as passing a bad id to a uuid column in Postgres (the old guard reports the driver message)."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ValueError(f'invalid input syntax for type uuid: "{value}"') from None


async def validate_mobile_token(token: str) -> HostIdentity:
    from app.modules.auth.models import MobileRefreshSession, MobileUser  # local import: models depend on core

    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.mobile_auth_jwt_secret,
            algorithms=["HS256", "HS384", "HS512"],
            options={"require": [], "verify_aud": False},
        )
    except jwt.PyJWTError:
        raise unauthorized("Access token is invalid or expired.") from None
    if payload.get("typ") != "mobile" or not payload.get("sub") or not payload.get("tenant"):
        raise unauthorized("Invalid access token.")
    user_id, tenant_id = _pg_uuid(payload["sub"]), _pg_uuid(payload["tenant"])
    async with sessionmaker()() as db:
        user = (
            await db.execute(
                select(MobileUser).where(
                    MobileUser.id == user_id, MobileUser.tenant_id == tenant_id, MobileUser.is_active.is_(True)
                )
            )
        ).scalar_one_or_none()
        if user is None:
            raise unauthorized("Mobile user is inactive or unavailable.")
        if payload.get("sid"):
            sid = _pg_uuid(payload["sid"])
            session = (
                await db.execute(
                    select(MobileRefreshSession).where(
                        MobileRefreshSession.id == sid,
                        MobileRefreshSession.user_id == user.id,
                        MobileRefreshSession.tenant_id == user.tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if session is None or session.revoked_at is not None or session.expires_at <= datetime.now(UTC):
                raise unauthorized("Mobile session is revoked or expired.")
    return HostIdentity(
        partner_id="vda-android-pilot",
        tenant_id=str(user.tenant_id),
        external_id=f"mobile-user:{user.id}",
        subject_abha_ref=f"mobile-user:{user.id}",
        scopes=["record_read", "conversation_retention"],
        auth_type="MOBILE",
        mobile_user_id=str(user.id),
        preferred_language=user.preferred_language,
    )


def _token_type(token: str) -> str | None:
    """The token's "typ" claim, read without checking it (the matching validator checks the signature)."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return None
    typ = claims.get("typ") if isinstance(claims, dict) else None
    return typ if isinstance(typ, str) else None


async def validate_token(token: str) -> HostIdentity:
    """MockHostIdentityService.validateToken"""
    if len(token.split(".")) == 3:
        if _token_type(token) == "rx-patient":  # the app's MPIN sign-in (prescription module): one token for the app
            from app.modules.rx.profile import host_identity

            return await host_identity(token)  # type: ignore[no-any-return]
        return await validate_mobile_token(token)
    settings = get_settings()
    if not settings.dev_auth_enabled:
        raise unauthorized("Development authentication is disabled.")
    expected = settings.dev_auth_token or "dev-token"
    is_admin = token == f"{expected}:admin"
    is_mo = token == f"{expected}:medical-officer"
    if token != expected and not is_admin and not is_mo:
        raise unauthorized("Invalid mock authorization token.")
    external = (
        "doctor@vdahealth.org"
        if is_mo
        else "admin@vdahealth.org"
        if is_admin
        else settings.dev_auth_external_id or "dev-host-user"
    )
    return HostIdentity(
        partner_id=settings.dev_auth_partner_id or "dev-partner",
        tenant_id=settings.dev_auth_tenant_id or "00000000-0000-0000-0000-000000000000",
        external_id=external,
        subject_abha_ref=settings.dev_auth_subject_abha_ref or "dev-subject-abha-ref",
        scopes=["record_read", "conversation_retention", "reminder_delivery"],
        auth_type="DEV",
        worker_role="CHO" if is_mo else settings.dev_auth_worker_role,
    )


async def require_identity(request: Request) -> HostIdentity:
    """AuthGuard. Use as a FastAPI dependency; the identity is also stored on request.state.user."""
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached  # type: ignore[no-any-return]
    header = request.headers.get("authorization")
    if not header:
        raise unauthorized("Missing Authorization header")
    parts = header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise unauthorized("Invalid Authorization header format")
    try:
        identity = await validate_token(parts[1])
    except HttpError as exc:
        raise unauthorized(exc.message) from None
    except Exception as exc:
        raise unauthorized(str(exc) or "Authentication failed") from None
    request.state.user = identity
    return identity
