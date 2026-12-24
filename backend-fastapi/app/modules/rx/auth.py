"""Sign-in for the prescription module, separate from the rest of the backend.

Staff (ANM, MO, admin): personal accounts in rx_staff (bcrypt hashes). Signing in returns a token signed with
RX_AUTH_SECRET, valid 12 hours, sent back in the X-Rx-Auth header (kept only for the browser tab). 5 wrong passwords
lock the account for 15 minutes; an address may try 20 times in 15 minutes. Turning an account off or resetting its
password signs it out everywhere (token_version).

Patients: a personal upload link per patient. The link carries a long random code after "#", so the code is never
sent in a URL to the server (it stays out of access logs); the page sends it in the X-Rx-Link header. Only the
code's SHA-256 is stored. A link works for RX_LINK_DAYS days (60), can be turned off or replaced at any time, can
only upload (at most RX_LINK_UPLOADS_PER_DAY photos a day, 5) and never shows prescription data.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from . import settings as cfg
from . import store

ROLES = ("anm", "mo", "admin")
TOKEN_HOURS = 12
MAX_FAILED = 5
LOCK_MINUTES = 15
IP_ATTEMPTS, IP_WINDOW_S = 20, 15 * 60
MIN_PASSWORD = 10
TOKEN_TYPE = "rx-staff"  # noqa: S105 (the token's type label, not a secret)


class RxError(Exception):
    """An error the module answers itself (its own JSON body, not the backend's patient-safe one)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Staff:
    id: int
    login: str
    name: str
    role: str

    @property
    def label(self) -> str:
        """Who did it, as stored with decisions and edits."""
        return f"{self.name} ({self.login})"


@dataclass(frozen=True)
class Patient:
    id: int
    code: str


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def password_ok(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise RxError(400, f"The password needs at least {MIN_PASSWORD} characters")


def random_password() -> str:
    """Easy to read out or type: 4 groups of 4 letters and digits, no look-alikes."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))


# ------------------------------------------------------------------ tokens
def _secret() -> str:
    secret = cfg.auth_secret()
    if len(secret) < 32:
        raise RxError(
            503, "Sign-in is not set up on this server (RX_AUTH_SECRET missing or shorter than 32 characters)"
        )
    return secret


def issue_token(staff: Staff, version: int) -> str:
    now = int(time.time())
    claims = {"typ": TOKEN_TYPE, "sub": str(staff.id), "ver": version, "iat": now, "exp": now + TOKEN_HOURS * 3600}
    return jwt.encode(claims, _secret(), algorithm="HS256")


async def staff_from_token(db: AsyncSession, token: str | None) -> Staff:
    if not token:
        raise RxError(401, "Please sign in")
    try:
        claims: dict[str, Any] = jwt.decode(token, _secret(), algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.ExpiredSignatureError as exc:
        raise RxError(401, "Signed out after 12 hours: please sign in again") from exc
    except jwt.PyJWTError as exc:
        raise RxError(401, "Please sign in") from exc
    if claims.get("typ") != TOKEN_TYPE:
        raise RxError(401, "Please sign in")
    row = await store.one(
        db,
        "SELECT id, login, name, role, active, token_version FROM rx_staff WHERE id = :id",
        {"id": int(claims["sub"])},
    )
    if not row or not row["active"] or row["token_version"] != claims.get("ver"):
        raise RxError(401, "Please sign in")
    return Staff(id=row["id"], login=row["login"], name=row["name"], role=row["role"])


def require_admin(staff: Staff) -> None:
    if staff.role != "admin":
        raise RxError(403, "Only an admin can do this")


# ------------------------------------------------------------------ signing in
_ip_attempts: dict[str, deque[float]] = defaultdict(deque)


def _ip_allowed(ip: str) -> bool:
    now = time.monotonic()
    q = _ip_attempts[ip]
    while q and now - q[0] > IP_WINDOW_S:
        q.popleft()
    if len(q) >= IP_ATTEMPTS:
        return False
    q.append(now)
    return True


async def login(db: AsyncSession, login_name: str, password: str, ip: str) -> tuple[str, Staff]:
    """Returns (token, staff). Every attempt is recorded; the reason for a failure is never shown to the caller."""
    who = login_name.strip().lower()
    if not _ip_allowed(ip):
        await store.event(db, who or "?", "auth", ip, "login_rate_limited")
        await db.commit()
        raise RxError(429, "Too many attempts from this network: wait 15 minutes")
    row = await store.one(
        db,
        "SELECT id, login, name, role, password_hash, active, failed_logins, locked_until, token_version"
        " FROM rx_staff WHERE login = :login",
        {"login": who},
    )
    now = datetime.now(UTC)
    if row and row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
        await store.event(db, who, "auth", row["id"], "login_locked")
        await db.commit()
        raise RxError(423, f"Too many wrong passwords: try again in {LOCK_MINUTES} minutes")
    if not row or not row["active"] or not password_ok(password, row["password_hash"]):
        if row:
            failed = row["failed_logins"] + 1
            lock = now + timedelta(minutes=LOCK_MINUTES) if failed >= MAX_FAILED else None
            await store.run(
                db,
                "UPDATE rx_staff SET failed_logins = :f, locked_until = :lock WHERE id = :id",
                {"f": 0 if lock else failed, "lock": lock, "id": row["id"]},
            )
        await store.event(db, who or "?", "auth", row["id"] if row else "-", "login_failed")
        await db.commit()
        raise RxError(401, "Wrong user name or password")
    await store.run(db, "UPDATE rx_staff SET failed_logins = 0, locked_until = NULL WHERE id = :id", {"id": row["id"]})
    staff = Staff(id=row["id"], login=row["login"], name=row["name"], role=row["role"])
    await store.event(db, staff.label, "auth", staff.id, "login")
    await db.commit()
    return issue_token(staff, row["token_version"]), staff


# ------------------------------------------------------------------ patient links
def new_link_code() -> tuple[str, str]:
    """(code shown once, hash stored)."""
    code = secrets.token_urlsafe(32)
    return code, link_hash(code)


def link_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def patient_from_link(db: AsyncSession, code: str | None) -> Patient:
    if not code or len(code) < 20:
        raise RxError(401, "This link does not work. Please ask your ANM for a new one.")
    row = await store.one(
        db,
        "SELECT id, code, link_active, link_expires_at FROM rx_patients WHERE link_hash = :h",
        {"h": link_hash(code)},
    )
    if not row or not row["link_active"]:
        raise RxError(401, "This link does not work. Please ask your ANM for a new one.")
    if row["link_expires_at"] and datetime.fromisoformat(row["link_expires_at"]) < datetime.now(UTC):
        raise RxError(401, "This link has expired. Please ask your ANM for a new one.")
    return Patient(id=row["id"], code=row["code"])
