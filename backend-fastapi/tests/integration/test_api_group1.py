"""In-process API tests for Phase 2 group 1 (sessions, demo patients, follow-ups) on the parity database."""

from __future__ import annotations

import secrets
import string
from datetime import date, timedelta

import httpx

ADMIN = {"Authorization": "Bearer dev-token:admin"}


def phone() -> str:
    return "95" + "".join(secrets.choice(string.digits) for _ in range(8))


async def patient_token(client: httpx.AsyncClient) -> str:
    r = await client.post(
        "/api/v1/auth/signup",
        json={
            "fullName": "Group One",
            "phone": phone(),
            "pin": "1234",
            "age": 50,
            "gender": "male",
            "state": "Haryana",
            "district": "Faridabad",
        },
    )
    return str(r.json()["token"])


async def test_sessions(client: httpx.AsyncClient) -> None:
    tok = {"Authorization": f"Bearer {await patient_token(client)}"}
    key = {"Idempotency-Key": "it-" + secrets.token_hex(4)}
    r = await client.post("/api/v1/sessions", headers=tok | key, json={"speaker": "self", "locale_hint": "en"})
    assert r.status_code == 201 and r.json()["capabilities"] == {"voice": True, "text": True, "streaming": False}
    again = await client.post("/api/v1/sessions", headers=tok | key, json={"speaker": "self", "locale_hint": "en"})
    assert again.json() == r.json() and again.headers["x-idempotent-replay"] == "true"
    conflict = await client.post("/api/v1/sessions", headers=tok | key, json={"speaker": "assisted"})
    assert conflict.status_code == 409
    bad = await client.post(
        "/api/v1/sessions", headers=tok | {"Idempotency-Key": "x" + secrets.token_hex(4)}, json={"speaker": "robot"}
    )
    assert bad.json()["error"]["code"] == "INVALID_SPEAKER"
    assisted = await client.post(
        "/api/v1/sessions", headers=tok | {"Idempotency-Key": "y" + secrets.token_hex(4)}, json={"speaker": "assisted"}
    )
    assert assisted.json()["error"]["code"] == "INVALID_ASSIST_CONTEXT"
    sid = r.json()["session_id"]
    assert (await client.post(f"/api/v1/sessions/{sid}/close", headers=tok)).status_code == 204
    assert (await client.post(f"/api/v1/sessions/{sid}/close", headers=tok)).status_code == 204
    other = await client.post(f"/api/v1/sessions/{sid}/close", headers=ADMIN)
    assert other.status_code == 403
    broken = await client.post("/api/v1/sessions/not-a-uuid/close", headers=tok)
    assert broken.status_code == 500 and broken.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    mismatch = await client.post(
        "/api/v1/sessions",
        headers=ADMIN | {"Idempotency-Key": "z" + secrets.token_hex(4)},
        json={"speaker": "self", "external_id": "x", "subject_abha_ref": "someone-else"},
    )
    assert mismatch.status_code == 403


async def test_demo_patients_and_follow_ups(client: httpx.AsyncClient) -> None:
    today = date.today()
    profile = {
        "scheduledEvents": [
            {
                "type": "CHECKUP",
                "title": "BP",
                "dueDate": (today - timedelta(days=1)).isoformat(),
                "guidance": "Visit soon",
            }
        ],
        "diagnoses": [{"name": "Hypertension"}, {"bad": 1}],
        "medications": [{"name": "Amlodipine", "dosage": "5 mg"}],
        "labResults": [{"name": "BP", "value": "140/90"}],
    }
    created = await client.post(
        "/api/v1/dev/demo/patients",
        headers=ADMIN,
        json={
            "name": "IT Demo",
            "age": 70,
            "gender": "male",
            "state": "Haryana",
            "district": "Faridabad",
            "dateOfBirth": "1956-01-02",
            "clinicalProfile": profile,
            "phoneNumber": "9999999999",
        },
    )
    assert created.status_code == 201 and created.json()["dateOfBirth"] == "1956-01-02"
    pid = created.json()["id"]
    assert (await client.post("/api/v1/dev/demo/patients", headers=ADMIN, json={"name": "x"})).status_code == 400
    listed = await client.get("/api/v1/dev/demo/patients", headers=ADMIN)
    assert any(p["id"] == pid for p in listed.json())
    by_external = await client.get(f"/api/v1/dev/demo/patients/{created.json()['syntheticPatientId']}", headers=ADMIN)
    assert by_external.json()["id"] == pid
    session = await client.post(f"/api/v1/dev/demo/patients/{pid}/session", headers=ADMIN)
    sid = session.json()["session_id"]
    ctx = (await client.get(f"/api/v1/dev/demo/sessions/{sid}/patient-context", headers=ADMIN)).json()["patient"]
    assert ctx["conditions"] == ["Hypertension"]
    assert ctx["medications"] == [{"name": "Amlodipine", "dosage": "5 mg"}]  # absent frequency is dropped
    assert ctx["labs"] == [{"name": "BP", "value": "140/90"}]
    fus = (await client.get(f"/api/v1/sessions/{sid}/follow-ups", headers=ADMIN)).json()
    due = next(f for f in fus["followUps"] if f["status"] == "ATTENDANCE_CHECK")
    url = f"/api/v1/sessions/{sid}/follow-ups/{due['id']}/attendance"
    assert (await client.post(url, headers=ADMIN, json={"attended": "yes"})).status_code == 400
    missed = await client.post(url, headers=ADMIN, json={"attended": False})
    assert missed.status_code == 201 and missed.json()["message"] == "Visit soon"
    assert (await client.post(url, headers=ADMIN, json={"attended": True})).status_code == 409
    demo = await client.post("/api/v1/dev/demo/session", headers=ADMIN)
    assert demo.status_code == 201 and demo.json()["development_demo"] is True
    no_ctx = await client.get(f"/api/v1/dev/demo/sessions/{demo.json()['session_id']}/patient-context", headers=ADMIN)
    assert no_ctx.status_code == 404 and no_ctx.json()["error"]["code"] == "PATIENT_CONTEXT_NOT_FOUND"
    assert (await client.get("/api/v1/dev/demo/patient-selection", headers=ADMIN)).json() == []
    sel = await client.post("/api/v1/dev/demo/patient-selection/p1/session", headers=ADMIN)
    assert sel.status_code == 404
    fb = await client.post(
        "/api/v1/dev/demo/feedback", headers=ADMIN, json={"syntheticPatientId": pid, "sessionId": sid, "helpful": True}
    )
    assert fb.json() == {"recorded": True}
    patched = await client.patch(f"/api/v1/dev/demo/patients/{pid}", headers=ADMIN, json={"age": "71", "extra": 1})
    # Object.assign + TypeORM save() echoes assigned values as sent: the string "71" comes back as "71" (checked
    # against the old backend 2026-12-09); the stored integer is 71.
    assert patched.json()["age"] == "71" and patched.json()["extra"] == 1
    assert (await client.delete(f"/api/v1/dev/demo/patients/{pid}", headers=ADMIN)).json() == {"deleted": True}
    assert (await client.get(f"/api/v1/dev/demo/patients/{pid}", headers=ADMIN)).status_code == 404
