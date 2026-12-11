"""Phase 1 gate: the two backends accept each other's tokens and PIN hashes (shared database during QA).

Needs both backends running on the same database (parity/run_old_backend.sh on :3001 and parity/run_new_backend.sh
on :8000, after parity/reset_env.sh). Skipped automatically when they are not reachable.
"""

from __future__ import annotations

import os
import secrets
import string

import httpx
import pytest

OLD = os.environ.get("OLD_BACKEND_URL", "http://localhost:3001/api/v1")
NEW = os.environ.get("NEW_BACKEND_URL", "http://localhost:8000/api/v1")


def _up(base: str) -> bool:
    try:
        return httpx.get(f"{base}/health/liveness", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not (_up(OLD) and _up(NEW)), reason="old and new backends not both running")


def _phone() -> str:
    return "97" + "".join(secrets.choice(string.digits) for _ in range(8))


def _next_token() -> str:
    alphabet = string.ascii_letters + string.digits + "-_"
    return "".join(secrets.choice(alphabet) for _ in range(43))


def _signup(base: str, phone: str) -> dict[str, object]:
    r = httpx.post(
        f"{base}/auth/signup",
        json={
            "fullName": "Cross Backend",
            "phone": phone,
            "pin": "2468",
            "age": 50,
            "gender": "female",
            "state": "Haryana",
            "district": "Faridabad",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def _profile(base: str, token: object) -> httpx.Response:
    return httpx.get(f"{base}/auth/profile", headers={"Authorization": f"Bearer {token}"})


@pytest.mark.parametrize(("issuer", "verifier"), [(OLD, NEW), (NEW, OLD)])
def test_access_token_accepted_by_other_backend(issuer: str, verifier: str) -> None:
    auth = _signup(issuer, _phone())
    a, b = _profile(issuer, auth["token"]), _profile(verifier, auth["token"])
    assert a.status_code == b.status_code == 200
    assert a.json() == b.json()


@pytest.mark.parametrize(("issuer", "verifier"), [(OLD, NEW), (NEW, OLD)])
def test_pin_hash_works_on_other_backend(issuer: str, verifier: str) -> None:
    phone = _phone()
    _signup(issuer, phone)
    r = httpx.post(f"{verifier}/auth/login", json={"phone": phone, "pin": "2468"})
    assert r.status_code == 201, r.text
    bad = httpx.post(f"{verifier}/auth/login", json={"phone": phone, "pin": "0000"})
    assert bad.status_code == 401


@pytest.mark.parametrize(("issuer", "rotator"), [(OLD, NEW), (NEW, OLD)])
def test_refresh_rotation_and_reuse_detection_across_backends(issuer: str, rotator: str) -> None:
    auth = _signup(issuer, _phone())
    nxt = _next_token()
    rotated = httpx.post(
        f"{rotator}/auth/refresh", json={"refreshToken": auth["refreshToken"], "nextRefreshToken": nxt}
    )
    assert rotated.status_code == 200, rotated.text
    assert _profile(issuer, rotated.json()["token"]).status_code == 200
    # Reusing the old refresh token with a different next token revokes the family on either backend.
    reuse = httpx.post(
        f"{issuer}/auth/refresh", json={"refreshToken": auth["refreshToken"], "nextRefreshToken": _next_token()}
    )
    assert reuse.status_code == 401
    assert _profile(rotator, rotated.json()["token"]).status_code == 401


def test_logout_on_one_backend_revokes_on_the_other() -> None:
    auth = _signup(OLD, _phone())
    assert httpx.post(f"{NEW}/auth/logout", json={"refreshToken": auth["refreshToken"]}).status_code == 200
    assert _profile(OLD, auth["token"]).status_code == 401
