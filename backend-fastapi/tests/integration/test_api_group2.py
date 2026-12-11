"""In-process API tests for Phase 2 group 2 (facilities, schemes) on the parity database (fixtures loaded)."""

from __future__ import annotations

import secrets
import string
from pathlib import Path

import httpx

ADMIN = {"Authorization": "Bearer dev-token:admin"}
NHA = Path(__file__).resolve().parents[2] / "parity" / "fixtures" / "nha-table.txt"
DOC = "44444444-0000-0000-0000-000000000001"
ACTIVE_DOC = "bda9c82c-3626-4eb1-b051-fb4cedcdf670"


async def patient(client: httpx.AsyncClient, state: str = "Haryana") -> dict[str, str]:
    phone = "94" + "".join(secrets.choice(string.digits) for _ in range(8))
    r = await client.post(
        "/api/v1/auth/signup",
        json={
            "fullName": "Group Two",
            "phone": phone,
            "pin": "1234",
            "age": 40,
            "gender": "female",
            "state": state,
            "district": "Faridabad",
        },
    )
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def test_facility_imports_and_filters(client: httpx.AsyncClient) -> None:
    structured = await client.post(
        "/api/v1/admin/facilities/import/structured",
        headers=ADMIN,
        json={
            "state": "Haryana",
            "scheme": "PMJAY",
            "source": "it",
            "sourceUpdatedAt": "2026-01-01T00:00:00Z",
            "rows": [
                {
                    "hospitalCode": "HOSP7IT001",
                    "hospitalName": "IT  CHC",
                    "district": "Faridabad",
                    "hospitalType": "CHC",
                    "specialityCodes": ["GM", " GM ", ""],
                },
                {"hospitalCode": "bad", "hospitalName": "x", "district": "y"},
            ],
        },
    )
    assert structured.status_code == 201 and structured.json()["skipped"] == 1
    again = await client.post(
        "/api/v1/admin/facilities/import/structured",
        headers=ADMIN,
        json={
            "state": "Haryana",
            "scheme": "PMJAY",
            "source": "it",
            "rows": [
                {"hospitalCode": "HOSP7IT001", "hospitalName": "IT CHC", "district": "Faridabad", "hospitalType": "CHC"}
            ],
        },
    )
    assert again.json()["updated"] == 1 and again.json()["associationsCreated"] == 0
    clash = await client.post(
        "/api/v1/admin/facilities/import/structured",
        headers=ADMIN,
        json={
            "state": "Haryana",
            "scheme": "PMJAY",
            "source": "it",
            "rows": [{"hospitalCode": "HOSP7IT001", "hospitalName": "Other Name", "district": "Faridabad"}],
        },
    )
    assert clash.json()["error"]["detail"]["message"] == "FACILITY_CODE_CONFLICT:HOSP7IT001"
    doc = await client.post(
        f"/api/v1/admin/facilities/import/documents/{DOC}", headers=ADMIN, json={"state": "Haryana"}
    )
    assert doc.status_code == 201 and doc.json()["imported"] == 3
    no_rows = await client.post(
        f"/api/v1/admin/facilities/import/documents/{ACTIVE_DOC}", headers=ADMIN, json={"state": "Haryana"}
    )
    assert no_rows.status_code == 400
    upload = await client.post(
        f"/api/v1/admin/facilities/import/documents/{DOC}/file",
        headers=ADMIN,
        files={"file": ("nha-table.txt", NHA.read_bytes(), "text/plain")},
        data={"state": "Haryana"},
    )
    assert upload.status_code == 201, upload.text
    bad_type = await client.post(
        f"/api/v1/admin/facilities/import/documents/{DOC}/file",
        headers=ADMIN,
        files={"file": ("x.exe", b"MZ", "application/octet-stream")},
        data={"state": "Haryana"},
    )
    assert bad_type.status_code == 400
    iphs = await client.get(
        "/api/v1/admin/facilities", headers=ADMIN, params={"iphsLevel": "CHC", "referralLevel": "SECONDARY"}
    )
    assert any(f["facilityId"] == "HOSP7IT001" for f in iphs.json())
    spec = await client.get("/api/v1/admin/facilities", headers=ADMIN, params={"speciality": "CARDIO"})
    assert {f["facilityId"] for f in spec.json()} >= {"PARITY-GEO-1", "PARITY-GEO-3"}
    scheme = await client.get(
        "/api/v1/admin/facilities", headers=ADMIN, params={"scheme": "PMJAY", "city": "Faridabad"}
    )
    assert scheme.status_code == 200
    staff_view = await client.get("/api/v1/admin/facilities", headers=ADMIN, params={"hospitalType": "nursing"})
    assert all("nursing" in (f["hospitalType"] or "").lower() for f in staff_view.json())
    tok = await patient(client)
    pf = await client.get("/api/v1/patient/facilities", headers=tok, params={"limit": "5"})
    assert pf.status_code == 200 and len(pf.json()["facilities"]) == 5


async def test_schemes(client: httpx.AsyncClient) -> None:
    sid = "IT-" + secrets.token_hex(3)
    base = {
        "schemeId": sid,
        "name": "IT Scheme",
        "geographyScope": "STATE",
        "state": "Kerala",
        "sourceDocumentId": ACTIVE_DOC,
        "requiredDocuments": ["Aadhaar"],
        "unknownField": 1,
    }
    created = await client.post("/api/v1/admin/schemes", headers=ADMIN, json=base)
    assert created.status_code == 201 and created.json()["unknownField"] == 1
    draft = await client.post(
        "/api/v1/admin/schemes",
        headers=ADMIN,
        json={**base, "sourceDocumentId": "44444444-0000-0000-0000-000000000002"},
    )
    assert draft.json()["error"]["detail"]["message"] == "SCHEME_SOURCE_DOCUMENT_MUST_BE_ACTIVE"
    tok = await patient(client)
    elig = await client.get(f"/api/v1/patient/schemes/{sid}/eligibility", headers=tok)
    assert elig.status_code == 404 and elig.json()["error"]["code"] == "SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE"
    kerala = await patient(client, "Kerala")
    ok = await client.get(f"/api/v1/patient/schemes/{sid}/eligibility", headers=kerala)
    assert ok.json()["scheme"]["requiredDocuments"] == ["Aadhaar"]
    listed = await client.get("/api/v1/patient/schemes", headers=kerala, params={"query": "it scheme"})
    assert any(s["id"] == sid for s in listed.json()["schemes"])
    assert (await client.get("/api/v1/patient/schemes", headers=ADMIN)).status_code == 401
    assert (await client.get("/api/v1/admin/schemes", headers=tok)).status_code == 403
