"""Ported from src/auth/auth.guard.spec.ts (AuthGuard -> require_identity)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.core.errors import HttpError
from app.core.security import identity as ident
from app.core.security.identity import HostIdentity

VALID = HostIdentity(
    partner_id="partner-001",
    tenant_id="tenant-001",
    external_id="user-ext-001",
    subject_abha_ref="abha-ref-001",
    scopes=["read", "write"],
)


def request(headers: dict[str, str]) -> Any:
    return SimpleNamespace(headers={k.lower(): v for k, v in headers.items()}, state=SimpleNamespace())


@pytest.fixture
def validator(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {"tokens": [], "result": VALID}

    async def fake(token: str) -> HostIdentity:
        calls["tokens"].append(token)
        if isinstance(calls["result"], BaseException):
            raise calls["result"]
        return calls["result"]  # type: ignore[no-any-return]

    monkeypatch.setattr(ident, "validate_token", fake)
    return calls


async def expect_401(req: Any, message: str | None = None) -> None:
    with pytest.raises(HttpError) as err:
        await ident.require_identity(req)
    assert err.value.status == 401
    if message:
        assert err.value.message == message


async def test_missing_authorization_header() -> None:
    await expect_401(request({}), "Missing Authorization header")


async def test_authorization_header_undefined() -> None:
    await expect_401(request({}))


async def test_rejects_token_without_bearer_prefix() -> None:
    await expect_401(request({"authorization": "token-only-no-bearer"}), "Invalid Authorization header format")


async def test_rejects_basic_scheme() -> None:
    await expect_401(request({"authorization": "Basic dXNlcjpwYXNz"}))


async def test_rejects_three_part_bearer() -> None:
    await expect_401(request({"authorization": "Bearer token extra"}))


async def test_valid_token_sets_user(validator: dict[str, Any]) -> None:
    req = request({"authorization": "Bearer valid-token-123"})
    assert await ident.require_identity(req) == VALID
    assert validator["tokens"] == ["valid-token-123"]
    assert req.state.user == VALID


async def test_lowercase_bearer_accepted(validator: dict[str, Any]) -> None:
    await ident.require_identity(request({"authorization": "bearer valid-token-456"}))
    assert validator["tokens"] == ["valid-token-456"]


async def test_validation_failure_message_passed_through(validator: dict[str, Any]) -> None:
    validator["result"] = RuntimeError("Token expired")
    await expect_401(request({"authorization": "Bearer expired-token"}), "Token expired")


async def test_non_error_exception_still_401(validator: dict[str, Any]) -> None:
    validator["result"] = RuntimeError("")
    await expect_401(request({"authorization": "Bearer bad-token"}), "Authentication failed")


async def test_tenant_comes_from_token_claims(validator: dict[str, Any]) -> None:
    validator["result"] = HostIdentity(partner_id="p", tenant_id="tenant-specific-abc", external_id="e")
    got = await ident.require_identity(request({"authorization": "Bearer tenant-token"}))
    assert got.tenant_id == "tenant-specific-abc"


# New: dev token rules (mock-host-identity.service.ts)
async def test_dev_tokens_resolve_roles() -> None:
    admin = await ident.validate_token("dev-token:admin")
    mo = await ident.validate_token("dev-token:medical-officer")
    assert admin.external_id == "admin@vdahealth.org" and admin.auth_type == "DEV"
    assert mo.external_id == "doctor@vdahealth.org" and mo.worker_role == "CHO"
    with pytest.raises(HttpError) as err:
        await ident.validate_token("nope")
    assert err.value.message == "Invalid mock authorization token."


def test_jwt_header_matches_jsonwebtoken() -> None:
    token = ident.sign_jwt({"sub": "a"}, "s")
    assert token.startswith("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.")  # {"alg":"HS256","typ":"JWT"}
