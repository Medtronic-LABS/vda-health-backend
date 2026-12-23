"""Patient sign-in (mPIN), profile and refresh sessions.

Ported from src/auth/mobile-auth.service.ts and src/auth/mobile-refresh-session.service.ts. Messages, ordering of
checks and side effects are kept exactly; they surface in `error.detail` and in the lockout behaviour.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import HttpError, bad_request, conflict, unauthorized
from app.core.jsjson import js_iso
from app.core.jstext import collapse_ws, js_trim, non_digits_removed
from app.core.security.identity import issue_mobile_token
from app.modules.auth.models import MobileRefreshSession, MobileUser, Tenant

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
REFRESH_LIFETIME = timedelta(days=30)
BCRYPT_COST = 12
DUPLICATE_PHONE = "An account already exists for this mobile number."


# ---- text helpers (private methods of MobileAuthService) --------------------------------------------


def normalize_phone(value: str) -> str:
    digits = non_digits_removed(value)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not re.fullmatch(r"[6-9][0-9]{9}", digits):
        raise bad_request("Enter a valid 10-digit Indian mobile number.")
    return digits


def clean_text(value: str) -> str:
    return js_trim(collapse_ws(re.sub("[\u0000-\u001f\u007f]", " ", value)))


def clean_optional(value: str | None) -> str | None:
    return (clean_text(value) or None) if value else None


def safe_profile(user: MobileUser) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "id": str(user.id),
        "fullName": user.full_name,
        "phone": user.phone,
        "age": user.age,
        "gender": user.gender,
        "state": user.state,
        "district": user.district,
        "language": user.preferred_language,
        "preferredLanguage": user.preferred_language,
    }
    if user.abha_number:
        profile["abhaNumber"] = user.abha_number
    profile["createdAt"] = js_iso(user.created_at)
    profile["updatedAt"] = js_iso(user.updated_at)
    return profile


# ---- refresh sessions -------------------------------------------------------------------------------


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _generate_refresh_token() -> str:
    return (
        base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    )  # randomBytes(32).toString('base64url')


async def _issue_refresh(db: AsyncSession, user: MobileUser) -> dict[str, str]:
    token = _generate_refresh_token()
    expires_at = datetime.now(UTC) + REFRESH_LIFETIME
    session = MobileRefreshSession(
        tenant_id=user.tenant_id,
        user_id=user.id,
        family_id=uuid.uuid4(),
        token_hash=_digest(token),
        expires_at=expires_at,
        revoked_at=None,
        replaced_by_id=None,
    )
    db.add(session)
    await db.flush()
    await db.commit()
    return {"sessionId": str(session.id), "refreshToken": token, "refreshExpiresAt": js_iso(expires_at) or ""}


async def _active_user(db: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID) -> MobileUser | None:
    return (
        await db.execute(
            select(MobileUser).where(
                MobileUser.id == user_id, MobileUser.tenant_id == tenant_id, MobileUser.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()


async def _rotate(db: AsyncSession, raw_token: str, next_token: str) -> tuple[MobileUser, str, str, str]:
    token_hash, next_hash = _digest(raw_token), _digest(next_token)
    if token_hash == next_hash:
        raise unauthorized("Refresh session is invalid.")
    reused = False
    async with db.begin():
        session = (
            await db.execute(
                select(MobileRefreshSession).where(MobileRefreshSession.token_hash == token_hash).with_for_update()
            )
        ).scalar_one_or_none()
        if session is None:
            raise unauthorized("Refresh session is invalid.")
        now = datetime.now(UTC)
        if session.replaced_by_id:
            replacement = (
                await db.execute(select(MobileRefreshSession).where(MobileRefreshSession.id == session.replaced_by_id))
            ).scalar_one_or_none()
            if (
                replacement is not None
                and replacement.token_hash == next_hash
                and replacement.revoked_at is None
                and replacement.expires_at > now
            ):
                user = await _active_user(db, session.user_id, session.tenant_id)
                if user is None:
                    raise unauthorized("Mobile user is inactive or unavailable.")
                return user, str(replacement.id), next_token, js_iso(replacement.expires_at) or ""
            await db.execute(
                update(MobileRefreshSession)
                .where(MobileRefreshSession.family_id == session.family_id, MobileRefreshSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            reused = True
        else:
            if session.revoked_at is not None or session.expires_at <= now:
                raise unauthorized("Refresh session is expired or revoked.")
            user = await _active_user(db, session.user_id, session.tenant_id)
            if user is None:
                raise unauthorized("Mobile user is inactive or unavailable.")
            nxt = MobileRefreshSession(
                tenant_id=user.tenant_id,
                user_id=user.id,
                family_id=session.family_id,
                token_hash=_digest(next_token),
                expires_at=session.expires_at,
                revoked_at=None,
                replaced_by_id=None,
            )
            db.add(nxt)
            await db.flush()
            session.revoked_at = datetime.now(UTC)
            session.replaced_by_id = nxt.id
            await db.flush()
            return user, str(nxt.id), next_token, js_iso(session.expires_at) or ""
    if reused:
        raise unauthorized("Refresh session has been reused.")
    raise AssertionError("unreachable")


async def _revoke(db: AsyncSession, raw_token: str) -> None:
    async with db.begin():
        session = (
            await db.execute(select(MobileRefreshSession).where(MobileRefreshSession.token_hash == _digest(raw_token)))
        ).scalar_one_or_none()
        if session is None:
            return
        await db.execute(
            update(MobileRefreshSession)
            .where(MobileRefreshSession.family_id == session.family_id, MobileRefreshSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )


# ---- MobileAuthService ------------------------------------------------------------------------------


async def _auth_response(db: AsyncSession, user: MobileUser, existing: dict[str, str] | None = None) -> dict[str, Any]:
    refresh = existing or await _issue_refresh(db, user)
    issued = issue_mobile_token(str(user.id), str(user.tenant_id), refresh["sessionId"])
    return {
        "token": issued["token"],
        "tokenType": "Bearer",
        "expiresAt": issued["expiresAt"],
        "expiresInSeconds": issued["expiresInSeconds"],
        "refreshToken": refresh["refreshToken"],
        "refreshExpiresAt": refresh["refreshExpiresAt"],
        "user": safe_profile(user),
    }


async def _ensure_tenant(db: AsyncSession, tenant_id: str) -> None:
    tid = uuid.UUID(tenant_id)
    if (await db.execute(select(Tenant.id).where(Tenant.id == tid))).first():
        return
    db.add(
        Tenant(
            id=tid,
            name=f"VDA Mobile Pilot {tenant_id[:8]}",
            domain=f"mobile-{tenant_id[:8]}.vda.local",
            status="ACTIVE",
        )
    )
    await db.commit()


def _hash_pin(pin: str) -> str:
    return bcrypt.hashpw(pin.encode(), bcrypt.gensalt(BCRYPT_COST)).decode()


def _check_pin(pin: str, pin_hash: str) -> bool:
    try:
        return bcrypt.checkpw(pin.encode(), pin_hash.encode())
    except ValueError:
        return False


async def signup(db: AsyncSession, dto: dict[str, Any]) -> dict[str, Any]:
    phone = normalize_phone(dto["phone"])
    if (await db.execute(select(MobileUser.id).where(MobileUser.phone == phone))).first():
        raise conflict(DUPLICATE_PHONE, code="PHONE_ALREADY_REGISTERED")
    tenant_id = get_settings().mobile_auth_tenant_id
    await _ensure_tenant(db, tenant_id)
    pin_hash = await asyncio.to_thread(_hash_pin, dto["pin"])
    user = MobileUser(
        tenant_id=uuid.UUID(tenant_id),
        full_name=clean_text(dto["fullName"]),
        phone=phone,
        pin_hash=pin_hash,
        age=int(dto["age"]),
        gender=dto["gender"],
        state=clean_text(dto["state"]),
        district=clean_text(dto["district"]),
        preferred_language=dto.get("preferredLanguage") or dto.get("language") or "hi",
        abha_number=clean_optional(dto.get("abhaNumber")),
        is_active=True,
        failed_login_attempts=0,
        locked_until=None,
    )
    db.add(user)
    try:
        await db.flush()
        await db.refresh(user)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505" or "23505" in str(exc.orig):
            raise conflict(
                "An account already exists for this mobile number.", code="PHONE_ALREADY_REGISTERED"
            ) from None
        raise
    return await _auth_response(db, user)


async def login(db: AsyncSession, dto: dict[str, Any]) -> dict[str, Any]:
    phone = normalize_phone(dto["phone"])
    user = (
        await db.execute(select(MobileUser).where(MobileUser.phone == phone, MobileUser.is_active.is_(True)).limit(1))
    ).scalar_one_or_none()
    if user is None:
        raise unauthorized("Invalid mobile number or PIN.", code="INVALID_CREDENTIALS")
    now = datetime.now(UTC)
    if user.locked_until and user.locked_until > now:
        raise HttpError("Too many failed attempts. Try again later.", 429, code="ACCOUNT_LOCKED")
    if not await asyncio.to_thread(_check_pin, dto["pin"], user.pin_hash):
        user.failed_login_attempts += 1
        if user.failed_login_attempts >= MAX_FAILED_LOGINS:
            user.locked_until = datetime.now(UTC) + LOCKOUT
            user.failed_login_attempts = 0
        await db.commit()
        raise unauthorized("Invalid mobile number or PIN.", code="INVALID_CREDENTIALS")
    if user.failed_login_attempts or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None
        await db.commit()
        await db.refresh(user)
    return await _auth_response(db, user)


async def _find_profile(db: AsyncSession, user_id: str, tenant_id: str) -> MobileUser:
    user = await _active_user(db, uuid.UUID(user_id), uuid.UUID(tenant_id))
    if user is None:
        raise unauthorized("Mobile user is inactive or unavailable.")
    return user


async def get_profile(db: AsyncSession, user_id: str, tenant_id: str) -> dict[str, Any]:
    return safe_profile(await _find_profile(db, user_id, tenant_id))


async def update_profile(db: AsyncSession, user_id: str, tenant_id: str, dto: dict[str, Any]) -> dict[str, Any]:
    user = await _find_profile(db, user_id, tenant_id)
    if "fullName" in dto:
        user.full_name = clean_text(dto["fullName"])
    if "age" in dto:
        user.age = dto["age"]
    if "gender" in dto:
        user.gender = dto["gender"]
    if "state" in dto:
        user.state = clean_text(dto["state"])
    if "district" in dto:
        user.district = clean_text(dto["district"])
    language = dto.get("preferredLanguage") or dto.get("language")
    if language is not None:
        user.preferred_language = language
    if "abhaNumber" in dto:
        user.abha_number = clean_optional(dto["abhaNumber"])
    await db.commit()
    await db.refresh(user)
    return safe_profile(user)


async def refresh(db: AsyncSession, raw_token: str, next_token: str) -> dict[str, Any]:
    user, session_id, token, expires = await _rotate(db, raw_token, next_token)
    return await _auth_response(db, user, {"sessionId": session_id, "refreshToken": token, "refreshExpiresAt": expires})


async def logout(db: AsyncSession, raw_token: str) -> None:
    await _revoke(db, raw_token)
