"""Group 2: facilities and schemes."""

from pathlib import Path

from parity.harness import Scenario, Step

DOC = "bda9c82c-3626-4eb1-b051-fb4cedcdf670"  # ACTIVE knowledge document in golden/seed.dump (IPHS 2022 CHC)

PATIENT = {
    "fullName": "Parity Directory",
    "phone": "9800000010",
    "pin": "1234",
    "age": 60,
    "gender": "male",
    "state": "Haryana",
    "district": "Faridabad",
    "language": "hi",
}
PATIENT_OTHER_STATE = {**PATIENT, "phone": "9800000011", "state": "Kerala", "district": "Ernakulam"}

NATIONAL = {
    "schemeId": "PARITY-NATIONAL",
    "name": "Parity National Scheme",
    "description": "Test scheme",
    "geographyScope": "NATIONAL",
    "eligibilityCriteria": "All citizens",
    "benefitsDescription": "Free care",
    "coverageInformation": "Up to 5 lakh",
    "requiredDocuments": ["Aadhaar", "Ration card"],
    "applicationProcess": "Visit hospital",
    "officialUrl": "https://example.org/national",
    "helpline": "14555",
    "sourceDocumentId": DOC,
    "sourceVersion": "2022",
    "active": True,
}
STATE = {
    **NATIONAL,
    "schemeId": "PARITY-HARYANA",
    "name": "Parity Haryana Scheme",
    "geographyScope": "STATE",
    "state": "Haryana",
    "officialUrl": "https://example.org/haryana",
}

facilities = Scenario(
    "facilities",
    "Patient and admin facility search",
    [
        Step("signup", "POST", "/auth/signup", json=PATIENT, capture={"tok": lambda b: b["token"]}),
        Step(
            "signup-other-state",
            "POST",
            "/auth/signup",
            json=PATIENT_OTHER_STATE,
            capture={"tok_k": lambda b: b["token"]},
        ),
        Step("patient-list", "GET", "/patient/facilities", auth="{tok}"),
        Step("patient-list-query", "GET", "/patient/facilities", auth="{tok}", params={"query": "civil", "limit": "5"}),
        Step("patient-list-limit-0", "GET", "/patient/facilities", auth="{tok}", params={"limit": "0"}),
        Step("patient-list-limit-999", "GET", "/patient/facilities", auth="{tok}", params={"limit": "999"}),
        Step("patient-list-other-state", "GET", "/patient/facilities", auth="{tok_k}"),
        Step("patient-list-staff-token", "GET", "/patient/facilities", auth="admin"),
        Step("patient-list-no-auth", "GET", "/patient/facilities"),
        Step("admin-list", "GET", "/admin/facilities", auth="admin"),
        Step(
            "admin-list-filters",
            "GET",
            "/admin/facilities",
            auth="admin",
            params={
                "state": "Haryana",
                "district": "Faridabad",
                "hospitalType": "PUBLIC",
                "pmjay": "true",
                "limit": "5",
            },
        ),
        Step(
            "admin-list-geo",
            "GET",
            "/admin/facilities",
            auth="admin",
            params={"latitude": "28.4089", "longitude": "77.3178", "limit": "3"},
        ),
        Step("admin-list-emergency", "GET", "/admin/facilities", auth="admin", params={"emergency": "true"}),
        Step("admin-list-patient-token", "GET", "/admin/facilities", auth="{tok}"),
        Step(
            "admin-import-structured",
            "POST",
            "/admin/facilities/import/structured",
            auth="admin",
            json={
                "state": "Haryana",
                "scheme": "PMJAY",
                "source": "parity-test",
                "sourceVersion": "1",
                "rows": [
                    {
                        "hospitalCode": "HOSP99PARITY1",
                        "hospitalName": "Parity  Test   CHC",
                        "district": "Faridabad",
                        "hospitalType": "PUBLIC",
                        "specialityCodes": ["GM"],
                    },
                    {"hospitalCode": "HOSP99PARITY1", "hospitalName": "Duplicate code", "district": "Faridabad"},
                    {"hospitalCode": "Hospital code", "hospitalName": "Header row", "district": "District"},
                    {
                        "hospitalCode": "HS99PARITY2",
                        "hospitalName": "Parity Private Hospital",
                        "district": "Faridabad",
                        "hospitalType": "PRIVATE",
                    },
                ],
            },
        ),
        Step(
            "admin-import-structured-reimport",
            "POST",
            "/admin/facilities/import/structured",
            auth="admin",
            json={
                "state": "Haryana",
                "scheme": "PMJAY",
                "source": "parity-test",
                "sourceVersion": "2",
                "rows": [
                    {
                        "hospitalCode": "HOSP99PARITY1",
                        "hospitalName": "Parity Test CHC Renamed",
                        "district": "Faridabad",
                    }
                ],
            },
        ),
        Step("admin-import-structured-empty", "POST", "/admin/facilities/import/structured", auth="admin", json={}),
        Step(
            "admin-import-document-unknown",
            "POST",
            "/admin/facilities/import/documents/00000000-0000-0000-0000-000000000001",
            auth="admin",
            json={"state": "Haryana", "district": "Faridabad"},
        ),
        Step("admin-list-after-import", "GET", "/admin/facilities", auth="admin", params={"query": "Parity"}),
    ],
)

schemes = Scenario(
    "schemes",
    "Scheme admin upsert, patient listing and eligibility",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**PATIENT, "phone": "9800000012"},
            capture={"tok": lambda b: b["token"]},
        ),
        Step("patient-list-empty", "GET", "/patient/schemes", auth="{tok}"),
        Step("admin-create-national", "POST", "/admin/schemes", auth="admin", json=NATIONAL),
        Step("admin-create-state", "POST", "/admin/schemes", auth="admin", json=STATE),
        Step("admin-update-national", "POST", "/admin/schemes", auth="admin", json={**NATIONAL, "helpline": "1800"}),
        Step(
            "admin-national-with-state",
            "POST",
            "/admin/schemes",
            auth="admin",
            json={**NATIONAL, "schemeId": "X1", "state": "Haryana"},
        ),
        Step(
            "admin-state-without-state",
            "POST",
            "/admin/schemes",
            auth="admin",
            json={**STATE, "schemeId": "X2", "state": None},
        ),
        Step(
            "admin-unknown-document",
            "POST",
            "/admin/schemes",
            auth="admin",
            json={**NATIONAL, "schemeId": "X3", "sourceDocumentId": "00000000-0000-0000-0000-000000000001"},
        ),
        Step("admin-list", "GET", "/admin/schemes", auth="admin"),
        Step("admin-list-state", "GET", "/admin/schemes", auth="admin", params={"state": "Kerala"}),
        Step("admin-list-scope", "GET", "/admin/schemes", auth="admin", params={"scope": "STATE", "query": "haryana"}),
        Step("admin-eligibility", "GET", "/admin/schemes/PARITY-NATIONAL/eligibility", auth="admin"),
        Step("admin-eligibility-unknown", "GET", "/admin/schemes/NOPE/eligibility", auth="admin"),
        Step("admin-create-patient-token", "POST", "/admin/schemes", auth="{tok}", json=NATIONAL),
        Step("patient-list", "GET", "/patient/schemes", auth="{tok}"),
        Step("patient-list-query", "GET", "/patient/schemes", auth="{tok}", params={"query": "haryana"}),
        Step("patient-eligibility", "GET", "/patient/schemes/PARITY-HARYANA/eligibility", auth="{tok}"),
        Step("patient-eligibility-unknown", "GET", "/patient/schemes/NOPE/eligibility", auth="{tok}"),
        Step("patient-list-no-auth", "GET", "/patient/schemes"),
    ],
)

SCENARIOS = [facilities, schemes]


NHA_FILE = Path(__file__).resolve().parents[1] / "fixtures" / "nha-table.txt"
NHA_DOC = "44444444-0000-0000-0000-000000000001"
DRAFT_DOC = "44444444-0000-0000-0000-000000000002"

facilities_more = Scenario(
    "facilities_more",
    "Document/file imports, distance, emergency ranking, speciality",
    [
        Step(
            "import-document",
            "POST",
            f"/admin/facilities/import/documents/{NHA_DOC}",
            auth="admin",
            json={"state": "Haryana", "sourceVersion": "2026-12", "sourceUrl": "https://example.org/nha"},
        ),
        Step(
            "import-document-no-state", "POST", f"/admin/facilities/import/documents/{NHA_DOC}", auth="admin", json={}
        ),
        Step(
            "import-document-draft",
            "POST",
            f"/admin/facilities/import/documents/{DRAFT_DOC}",
            auth="admin",
            json={"state": "Haryana"},
        ),
        Step(
            "import-file",
            "POST",
            f"/admin/facilities/import/documents/{NHA_DOC}/file",
            auth="admin",
            files={"file": ("nha-table.txt", NHA_FILE.read_bytes(), "text/plain")},
            form={"state": "Haryana"},
        ),
        Step(
            "import-file-checksum-mismatch",
            "POST",
            f"/admin/facilities/import/documents/{NHA_DOC}/file",
            auth="admin",
            files={"file": ("nha-table.txt", b"Hospital ID  Hospital Name\nother", "text/plain")},
            form={"state": "Haryana"},
        ),
        Step(
            "import-file-missing",
            "POST",
            f"/admin/facilities/import/documents/{NHA_DOC}/file",
            auth="admin",
            form={"state": "Haryana"},
        ),
        Step("list-imported", "GET", "/admin/facilities", auth="admin", params={"query": "Parity", "limit": "20"}),
        Step(
            "geo-nearest",
            "GET",
            "/admin/facilities",
            auth="admin",
            params={"latitude": "28.40", "longitude": "77.31", "query": "Parity", "limit": "3"},
        ),
        Step("emergency", "GET", "/admin/facilities", auth="admin", params={"emergency": "true", "query": "Parity"}),
        Step("speciality", "GET", "/admin/facilities", auth="admin", params={"speciality": "CARDIO"}),
        Step(
            "public-only",
            "GET",
            "/admin/facilities",
            auth="admin",
            params={"hospitalType": "public", "query": "Parity"},
        ),
        Step("locality", "GET", "/admin/facilities", auth="admin", params={"locality": "ballab"}),
        Step(
            "district-alias",
            "GET",
            "/admin/facilities",
            auth="admin",
            params={"district": "Faridabad district", "limit": "2"},
        ),
        Step("iphs-level", "GET", "/admin/facilities", auth="admin", params={"iphsLevel": "HWC_PHC"}),
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**PATIENT, "phone": "9800000013"},
            capture={"tok": lambda b: b["token"]},
        ),
        Step("patient-list", "GET", "/patient/facilities", auth="{tok}", params={"limit": "50"}),
        Step("patient-query", "GET", "/patient/facilities", auth="{tok}", params={"query": "Parity"}),
    ],
)

SCENARIOS.append(facilities_more)
