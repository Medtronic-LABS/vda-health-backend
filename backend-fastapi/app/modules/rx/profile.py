"""The patient's profile, and one sign-in for the whole app (2026-12-28, user: "only one type of auth: MPIN").

The patient signs up once with the module's MPIN sign-in (auth.py). The profile (age, gender, state, district, language,
ABHA number) is kept in the backend's existing patient table (`mobile_users`), because chat (/sessions), directions and
schemes read it from there: district picks the hospital list, language the reply language, state the schemes. Each
rx patient is linked to one such row (`rx_patients.mobile_user_id`), and `host_identity` lets those endpoints accept the
rx patient token (called from app.core.security.identity). The linked row's PIN is unusable on purpose, so the old
/auth/login cannot sign these patients in: the MPIN is the only way.

Name and mobile number stay in rx_patients (staff screens, sign-in); the name is copied to the linked row. The
profile is never sent to the AI; the ABHA number is never written to the audit log.
"""

from __future__ import annotations

import re
import secrets
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.auth.models import MobileUser, Tenant

from . import settings as cfg
from . import store
from .auth import RxError

GENDERS = ("male", "female", "other")
LANGUAGES = ("hi", "en", "ta", "kn")  # the languages the existing chat supports
FIELDS = ("age", "gender", "state", "district", "language", "abha_number")


def clean(data: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    """Check the profile fields; friendly messages. `partial`: only the fields sent (profile change)."""
    out: dict[str, Any] = {}
    if "age" in data or not partial:
        try:
            age = int(data.get("age"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            age = 0
        if not 1 <= age <= 120:
            raise RxError(400, "Enter your age (1 to 120)")
        out["age"] = age
    if "gender" in data or not partial:
        gender = str(data.get("gender") or "").strip().lower()
        if gender not in GENDERS:
            raise RxError(400, "Choose male, female or other")
        out["gender"] = gender
    if "district" in data or not partial:
        district = " ".join(str(data.get("district") or "").split())
        if not 1 <= len(district) <= 100:
            raise RxError(400, "Choose your district")
        out["district"] = district
    if "state" in data or not partial:
        state = " ".join(str(data.get("state") or "").split()) or cfg.default_state()
        if not 2 <= len(state) <= 100:
            raise RxError(400, "Choose your state")
        out["state"] = state
    if "language" in data or not partial:
        language = str(data.get("language") or "hi").strip().lower()
        if language not in LANGUAGES:
            raise RxError(400, "Choose a language")
        out["language"] = language
    if "abha_number" in data or not partial:
        out["abha_number"] = abha(data.get("abha_number"))
    return out


def abha(value: Any) -> str | None:
    """ABHA number: optional; 14 digits, stored as XX-XXXX-XXXX-XXXX."""
    digits = re.sub(r"[\s-]", "", str(value or ""))
    if not digits:
        return None
    if not re.fullmatch(r"\d{14}", digits):
        raise RxError(400, "The ABHA number has 14 digits")
    return f"{digits[:2]}-{digits[2:6]}-{digits[6:10]}-{digits[10:]}"


def _unusable_pin() -> str:
    """Not a bcrypt hash: the old /auth/login can never accept a PIN for this row (MPIN sign-in only)."""
    return "rx-mpin-only:" + secrets.token_hex(16)


async def _tenant(db: AsyncSession) -> uuid.UUID:
    tid = uuid.UUID(get_settings().mobile_auth_tenant_id)
    if not (await db.execute(select(Tenant.id).where(Tenant.id == tid))).first():
        db.add(
            Tenant(
                id=tid,
                name=f"VDA Mobile Pilot {str(tid)[:8]}",
                domain=f"mobile-{str(tid)[:8]}.vda.local",
                status="ACTIVE",
            )
        )
        await db.flush()
    return tid


async def link(db: AsyncSession, patient_id: int, name: str, phone: str, fields: dict[str, Any]) -> uuid.UUID:
    """Create the linked profile row for a new patient (inside the caller's transaction; the caller commits)."""
    taken = (await db.execute(select(MobileUser.id).where(MobileUser.phone == phone))).first()
    if taken:  # registered in the older app sign-in: never attach someone else's chats to this account
        raise RxError(409, "This mobile number is already registered: sign in with your MPIN")
    user = MobileUser(
        tenant_id=await _tenant(db),
        full_name=name,
        phone=phone,
        pin_hash=_unusable_pin(),
        age=fields["age"],
        gender=fields["gender"],
        state=fields["state"],
        district=fields["district"],
        preferred_language=fields["language"],
        abha_number=fields["abha_number"],
        is_active=True,
        failed_login_attempts=0,
        locked_until=None,
    )
    db.add(user)
    await db.flush()
    await store.run(db, "UPDATE rx_patients SET mobile_user_id = :u WHERE id = :id", {"u": user.id, "id": patient_id})
    return user.id


async def _linked(db: AsyncSession, patient_id: int) -> MobileUser | None:
    uid = await store.value(db, "SELECT mobile_user_id FROM rx_patients WHERE id = :id", {"id": patient_id})
    if not uid:
        return None
    return (await db.execute(select(MobileUser).where(MobileUser.id == uuid.UUID(str(uid))))).scalar_one_or_none()


def view(user: MobileUser | None) -> dict[str, Any]:
    if user is None:  # signed up before profiles existed: the app asks for the profile (POST /rx/patient/profile)
        return {f: None for f in FIELDS} | {"profile_complete": False}
    return {
        "age": user.age,
        "gender": user.gender,
        "state": user.state,
        "district": user.district,
        "language": user.preferred_language,
        "abha_number": user.abha_number,
        "profile_complete": True,
    }


async def get(db: AsyncSession, patient_id: int) -> dict[str, Any]:
    return view(await _linked(db, patient_id))


async def change(db: AsyncSession, patient_id: int, name: str, phone: str, data: dict[str, Any]) -> dict[str, Any]:
    """Change the fields sent; a patient without a profile yet must send all required ones. The caller commits."""
    user = await _linked(db, patient_id)
    if user is None:
        await link(db, patient_id, name, phone, clean(data))
        return await get(db, patient_id)
    fields = clean(data, partial=True)
    for key, value in fields.items():
        setattr(user, "preferred_language" if key == "language" else key, value)
    user.full_name = name
    await db.flush()
    return view(user)


async def host_identity(token: str) -> Any:
    """The rx patient token as the identity the rest of the backend uses (chat, directions, schemes)."""
    from app.core.db import sessionmaker
    from app.core.errors import unauthorized
    from app.core.security.identity import HostIdentity

    from . import auth

    if not cfg.enabled():
        raise unauthorized("Invalid access token.")
    async with sessionmaker()() as db:
        try:
            patient = await auth.patient_from_token(db, f"Bearer {token}")
        except RxError:
            raise unauthorized("Access token is invalid or expired.") from None
        user = await _linked(db, patient.id)
    if user is None or not user.is_active:
        raise unauthorized("Complete your profile first (POST /api/v1/rx/patient/profile).")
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
