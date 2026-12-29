"""Sign-in for the prescription module, separate from the rest of the backend.

Staff (two roles, 2026-12-28: admin, and health care provider = HCP, e.g. ANM or MO): personal accounts in
rx_staff (bcrypt hashes). Signing in returns a token signed with
RX_AUTH_SECRET, valid 12 hours, sent back in the X-Rx-Auth header (kept only for the browser tab). 5 wrong passwords
lock the account for 15 minutes; an address may try 20 times in 15 minutes. Turning an account off or resetting its
password signs it out everywhere (token_version).

Patients (2026-12-28, user: patients sign in themselves in the app; the ANM-made upload links were a demo and are
gone): an account per mobile number with a 4- or 6-digit MPIN, stored only as a bcrypt hash. Signing in returns a
token signed with RX_AUTH_SECRET, valid 30 days, sent as "Authorization: Bearer <token>". 5 wrong MPINs lock the
account for 15 minutes; an address may try 20 sign-ins in 15 minutes and create 10 accounts an hour. Trivial MPINs
(1111, 1234, 4321 ...) are refused. Staff can reset a forgotten MPIN (a new one shown once) or turn an account off;
both sign the patient out everywhere. The patient side never returns prescription data, only the state of a photo.
"""

from __future__ import annotations

import itertools
import re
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

ROLES = ("hcp", "admin")  # HCP = health care provider (ANM, MO): reviews prescriptions
TOKEN_HOURS = 12
MAX_FAILED = 5
LOCK_MINUTES = 15
IP_ATTEMPTS, IP_WINDOW_S = 20, 15 * 60  # FAILED sign-ins per network address (a clinic shares one Wi-Fi)
MIN_PASSWORD = 10
TOKEN_TYPE = "rx-staff"  # noqa: S105 (the token's type label, not a secret)
PATIENT_TOKEN_TYPE = "rx-patient"  # noqa: S105 (a label, not a secret)
PATIENT_TOKEN_DAYS = 30
PHONE = re.compile(r"[6-9]\d{9}")  # Indian mobile number, 10 digits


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
    name: str
    phone: str

    @property
    def label(self) -> str:
        """Who did it, in the audit log (never the full number)."""
        return f"patient {self.id} (…{self.phone[-4:]})"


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


REVIEWERS = ("hcp",)


def require_admin(staff: Staff) -> None:
    """Admins manage staff and patient accounts and read the logs; they do not review prescriptions."""
    if staff.role != "admin":
        raise RxError(403, "Only an admin can do this")


def require_reviewer(staff: Staff) -> None:
    """Only health care providers (HCP: ANM, MO) review prescriptions (user, 2026-12-28: separate from admins)."""
    if staff.role not in REVIEWERS:
        raise RxError(403, "Only a health care provider (HCP) can review prescriptions")


# ------------------------------------------------------------------ signing in
_ip_attempts: dict[str, deque[float]] = defaultdict(deque)


def _ip_allowed(ip: str) -> bool:
    """False after IP_ATTEMPTS failed sign-ins from this address in 15 minutes. Successful sign-ins do not count, so
    many patients can sign in from one clinic Wi-Fi (Flutter test feedback, 2026-12-29)."""
    now = time.monotonic()
    q = _ip_attempts[ip]
    while q and now - q[0] > IP_WINDOW_S:
        q.popleft()
    return len(q) < IP_ATTEMPTS


def _ip_failed(ip: str) -> None:
    _ip_attempts[ip].append(time.monotonic())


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
        _ip_failed(ip)
        await store.event(db, who or "?", "auth", row["id"] if row else "-", "login_failed")
        await db.commit()
        raise RxError(401, "Wrong user name or password")
    await store.run(db, "UPDATE rx_staff SET failed_logins = 0, locked_until = NULL WHERE id = :id", {"id": row["id"]})
    staff = Staff(id=row["id"], login=row["login"], name=row["name"], role=row["role"])
    await store.event(db, staff.label, "auth", staff.id, "login")
    await db.commit()
    return issue_token(staff, row["token_version"]), staff


# ------------------------------------------------------------------ patients (phone + MPIN)
def normalise_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if not PHONE.fullmatch(digits):
        raise RxError(400, "Enter a 10-digit mobile number")
    return digits


def check_mpin(mpin: str) -> None:
    """4 or 6 digits; not all the same digit and not a straight run up or down (1234, 4321, 123456)."""
    if not re.fullmatch(r"\d{4}|\d{6}", mpin or ""):
        raise RxError(400, "The MPIN must be 4 or 6 digits")
    steps = {int(b) - int(a) for a, b in itertools.pairwise(mpin)}
    if steps in ({0}, {1}, {-1}):
        raise RxError(400, "Choose an MPIN that is harder to guess")


def random_mpin() -> str:
    while True:
        mpin = "".join(secrets.choice("0123456789") for _ in range(4))
        try:
            check_mpin(mpin)
            return mpin
        except RxError:
            continue


def issue_patient_token(patient: Patient, version: int) -> str:
    now = int(time.time())
    claims = {
        "typ": PATIENT_TOKEN_TYPE,
        "sub": str(patient.id),
        "ver": version,
        "iat": now,
        "exp": now + PATIENT_TOKEN_DAYS * 86400,
    }
    return jwt.encode(claims, _secret(), algorithm="HS256")


async def patient_from_token(db: AsyncSession, authorization: str | None) -> Patient:
    token = (authorization or "").removeprefix("Bearer ").strip() if authorization else ""
    if not token:
        raise RxError(401, "Please sign in")
    try:
        claims: dict[str, Any] = jwt.decode(token, _secret(), algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError as exc:
        raise RxError(401, "Please sign in again") from exc
    if claims.get("typ") != PATIENT_TOKEN_TYPE:
        raise RxError(401, "Please sign in")
    row = await store.one(
        db, "SELECT id, name, phone, active, token_version FROM rx_patients WHERE id = :id", {"id": int(claims["sub"])}
    )
    if not row or not row["active"] or not row["phone"] or row["token_version"] != claims.get("ver"):
        raise RxError(401, "Please sign in again")
    return Patient(id=row["id"], name=row["name"], phone=row["phone"])


_signups: dict[str, deque[float]] = defaultdict(deque)


def _signup_allowed(ip: str) -> bool:
    now = time.monotonic()
    q = _signups[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= cfg.signups_per_hour():
        return False
    q.append(now)
    return True


async def patient_signup(
    db: AsyncSession, phone: str, name: str, mpin: str, ip: str, profile_data: dict[str, Any] | None = None
) -> tuple[str, Patient]:
    """New account: mobile number, name, MPIN and the profile (profile.py; kept with the backend's patient record so
    chat, directions and schemes accept the same token)."""
    from . import profile

    number = normalise_phone(phone)
    name = " ".join((name or "").split())
    if not 2 <= len(name) <= 100:
        raise RxError(400, "Enter your name")
    check_mpin(mpin)
    fields = profile.clean(profile_data or {})
    if not _signup_allowed(ip):
        raise RxError(429, "Too many new accounts from this network: try again later")
    if await store.value(db, "SELECT 1 FROM rx_patients WHERE phone = :p", {"p": number}):
        raise RxError(409, "This mobile number is already registered: sign in with your MPIN")
    pid = await store.value(
        db,
        "INSERT INTO rx_patients (name, phone, mpin_hash, created_by) VALUES (:n, :p, :h, 'self') RETURNING id",
        {"n": name, "p": number, "h": hash_password(mpin)},
    )
    patient = Patient(id=int(pid), name=name, phone=number)
    await profile.link(db, patient.id, name, number, fields)
    await store.event(db, patient.label, "patient", pid, "patient_signed_up", {"district": fields["district"]})
    await db.commit()
    return issue_patient_token(patient, 1), patient


async def patient_login(db: AsyncSession, phone: str, mpin: str, ip: str) -> tuple[str, Patient]:
    """Same protection as staff sign-in; the reason for a failure is never shown."""
    try:
        number = normalise_phone(phone)
    except RxError as exc:
        raise RxError(401, "Wrong mobile number or MPIN") from exc
    if not _ip_allowed(ip):
        raise RxError(429, "Too many attempts from this network: wait 15 minutes")
    row = await store.one(
        db,
        "SELECT id, name, phone, mpin_hash, active, failed_logins, locked_until, token_version FROM rx_patients"
        " WHERE phone = :p",
        {"p": number},
    )
    now = datetime.now(UTC)
    if row and row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
        await store.event(db, f"…{number[-4:]}", "auth", row["id"], "patient_login_locked")
        await db.commit()
        raise RxError(423, f"Too many wrong MPINs: try again in {LOCK_MINUTES} minutes")
    if not row or not row["active"] or not row["mpin_hash"] or not password_ok(mpin, row["mpin_hash"]):
        if row:
            failed = row["failed_logins"] + 1
            lock = now + timedelta(minutes=LOCK_MINUTES) if failed >= MAX_FAILED else None
            await store.run(
                db,
                "UPDATE rx_patients SET failed_logins = :f, locked_until = :lock WHERE id = :id",
                {"f": 0 if lock else failed, "lock": lock, "id": row["id"]},
            )
        _ip_failed(ip)
        await store.event(db, f"…{number[-4:]}", "auth", row["id"] if row else "-", "patient_login_failed")
        await db.commit()
        raise RxError(401, "Wrong mobile number or MPIN")
    await store.run(
        db,
        "UPDATE rx_patients SET failed_logins = 0, locked_until = NULL, last_login_at = now() WHERE id = :id",
        {"id": row["id"]},
    )
    patient = Patient(id=row["id"], name=row["name"], phone=row["phone"])
    await store.event(db, patient.label, "auth", patient.id, "patient_login")
    await db.commit()
    return issue_patient_token(patient, row["token_version"]), patient
