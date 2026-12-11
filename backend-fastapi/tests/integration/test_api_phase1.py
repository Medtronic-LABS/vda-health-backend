"""In-process API tests for Phase 1 against the parity database (vda_parity) and parity Redis (:6380).

Skipped when that database is not reachable. Run parity/reset_env.sh first for a clean state.
"""

from __future__ import annotations

import secrets
import string

import httpx


def phone() -> str:
    return "96" + "".join(secrets.choice(string.digits) for _ in range(8))


def nxt() -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits + "-_") for _ in range(43))


SIGNUP = {
    "fullName": "  Int Test  ",
    "pin": "1357",
    "age": "44",
    "gender": "male",
    "state": "Haryana",
    "district": "Faridabad",
    "abhaNumber": "91-0000-0000-0000",
}


async def test_patient_lifecycle(client: httpx.AsyncClient) -> None:
    p = phone()
    r = await client.post("/api/v1/auth/signup", json={**SIGNUP, "phone": f"+91 {p}"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["user"]["fullName"] == "Int Test" and body["user"]["age"] == 44 and body["user"]["phone"] == p
    assert r.headers["content-type"] == "application/json; charset=utf-8" and "x-ratelimit-limit" in r.headers
    tok, ref = body["token"], body["refreshToken"]
    dup = await client.post("/api/v1/auth/signup", json={**SIGNUP, "phone": p})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "PHONE_ALREADY_REGISTERED"
    bad_phone = await client.post("/api/v1/auth/signup", json={**SIGNUP, "phone": "12345"})
    assert bad_phone.json()["error"]["detail"]["message"] == "Enter a valid 10-digit Indian mobile number."

    prof = await client.get("/api/v1/auth/profile", headers={"Authorization": f"Bearer {tok}"})
    assert prof.status_code == 200 and prof.json()["abhaNumber"] == "91-0000-0000-0000"
    upd = await client.put(
        "/api/v1/auth/profile",
        headers={"Authorization": f"Bearer {tok}"},
        json={"language": "en", "abhaNumber": None, "district": "Palwal"},
    )
    assert upd.status_code == 200 and upd.json()["preferredLanguage"] == "en" and "abhaNumber" not in upd.json()
    staff = await client.get("/api/v1/auth/profile", headers={"Authorization": "Bearer dev-token:admin"})
    assert (
        staff.status_code == 401 and staff.json()["error"]["detail"]["message"] == "Mobile authentication is required."
    )

    login = await client.post("/api/v1/auth/login", json={"phone": p, "pin": "1357"})
    assert login.status_code == 201
    for _ in range(5):
        wrong = await client.post("/api/v1/auth/login", json={"phone": p, "pin": "0000"})
        assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "INVALID_CREDENTIALS"
    locked = await client.post("/api/v1/auth/login", json={"phone": p, "pin": "1357"})
    assert locked.status_code == 429 and locked.json()["error"]["detail"] == {}
    assert locked.json()["error"]["code"] == "ACCOUNT_LOCKED" and locked.json()["error"]["patient_safe_message"]["hi"]

    n1 = nxt()
    rot = await client.post("/api/v1/auth/refresh", json={"refreshToken": ref, "nextRefreshToken": n1})
    assert rot.status_code == 200 and rot.json()["refreshToken"] == n1
    again = await client.post("/api/v1/auth/refresh", json={"refreshToken": ref, "nextRefreshToken": n1})
    assert again.status_code == 200, "retrying the same rotation returns the same replacement"
    reuse = await client.post("/api/v1/auth/refresh", json={"refreshToken": ref, "nextRefreshToken": nxt()})
    assert reuse.status_code == 401 and reuse.json()["error"]["detail"]["message"] == "Refresh session has been reused."
    same = await client.post("/api/v1/auth/refresh", json={"refreshToken": n1, "nextRefreshToken": n1})
    assert same.status_code == 401
    out = await client.post("/api/v1/auth/logout", json={"refreshToken": n1})
    assert out.status_code == 200 and out.json() == {"success": True}
    unknown = await client.post("/api/v1/auth/logout", json={"refreshToken": nxt()})
    assert unknown.status_code == 200


async def test_staff_login_and_dev_token(client: httpx.AsyncClient) -> None:
    ok = await client.post("/api/v1/dev/auth/admin-login", json={"identifier": " ADMIN ", "password": "it-admin-pass"})
    assert ok.status_code == 201 and ok.json()["token"] == "dev-token:admin"
    wrong = await client.post("/api/v1/dev/auth/admin-login", json={"identifier": "admin", "password": "x"})
    assert wrong.status_code == 401
    doctor_blank = await client.post("/api/v1/dev/auth/admin-login", json={"identifier": "doctor", "password": " "})
    assert doctor_blank.status_code == 401
    token = await client.get("/api/v1/dev/auth/token")
    assert token.status_code == 200 and token.json() == {"token": "dev-token"}


async def test_routing_and_errors(client: httpx.AsyncClient) -> None:
    root = await client.get("/api/v1")
    assert root.text == "Hello World!" and root.headers["content-type"] == "text/html; charset=utf-8"
    assert (await client.get("/api/v1/health/")).status_code == 200
    assert (await client.get("/API/V1/HEALTH")).status_code == 200
    miss = await client.delete("/api/v1/auth/login")
    assert miss.status_code == 404 and miss.json()["error"]["detail"]["message"] == "Cannot DELETE /api/v1/auth/login"
    bad = await client.post("/api/v1/auth/login", content=b"{bad", headers={"content-type": "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_REQUEST"
    text_body = await client.post("/api/v1/auth/login", content=b"x", headers={"content-type": "text/plain"})
    assert text_body.status_code == 400 and len(text_body.json()["error"]["detail"]["message"]) == 4
    metrics = await client.get("/metrics")
    assert metrics.text.startswith("# HELP vda_turns_total")
    assert (await client.get("/api/v1/health/readiness")).json()["services"]["abdm_provider"] == "development_fixture"
    cid = await client.get("/api/v1/health", headers={"x-correlation-id": "abc"})
    assert cid.headers["x-correlation-id"] == "abc"
    docs = await client.get("/api/v1/docs-json")
    assert docs.status_code == 200 and "/api/v1/auth/login" in docs.json()["paths"]
