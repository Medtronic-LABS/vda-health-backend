"""In-process API tests for Phase 2 group 4 (prescriptions, medical reports) on the parity database.

Ports the DB-touching Jest cases:
  src/prescriptions/prescription.service.spec.ts  (all cases: verify / reject / currentSessionState)
  src/reports/medical-report.service.spec.ts      (detail, list, source, confirmReplacement, the consent field)
The Jest specs mock the repositories with in-memory records; here the same records are inserted for a fresh mobile
patient and removed afterwards. The worker is the dev token (`DEV_AUTH_WORKER_ROLE=CHO`). Firebase is not
configured in tests and no Gemini call is made (no upload here goes through the provider).
"""

from __future__ import annotations

import json
import re
import secrets
import string
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.db import sessionmaker
from app.modules.notifications.service import PushStore, push_notifications
from app.modules.prescriptions.models import MedicalReport, Prescription
from app.modules.sessions.models import Session

ADMIN = {"Authorization": "Bearer dev-token:admin"}
TENANT = uuid.UUID("00000000-0000-0000-0000-000000000000")


class Patient:
    def __init__(self, headers: dict[str, str], user_id: str, session_id: str) -> None:
        self.headers, self.user_id, self.session_id = headers, user_id, session_id
        self.ref = f"mobile-user:{user_id}"


async def new_patient(client: httpx.AsyncClient) -> Patient:
    phone = "94" + "".join(secrets.choice(string.digits) for _ in range(8))
    r = await client.post(
        "/api/v1/auth/signup",
        json={
            "fullName": "Group Four",
            "phone": phone,
            "pin": "1234",
            "age": 41,
            "gender": "female",
            "state": "Haryana",
            "district": "Faridabad",
        },
    )
    assert r.status_code == 201, r.text
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    return Patient(headers, r.json()["user"]["id"], await new_session(client, headers))


async def new_session(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    s = await client.post(
        "/api/v1/sessions",
        headers=headers | {"Idempotency-Key": "g4-" + secrets.token_hex(6)},
        json={"speaker": "self", "locale_hint": "en"},
    )
    assert s.status_code == 201, s.text
    return str(s.json()["session_id"])


@pytest.fixture
async def cleanup() -> AsyncIterator[list[str]]:
    """Patient refs whose prescriptions / medical reports are deleted after the test."""
    refs: list[str] = []
    yield refs
    async with sessionmaker()() as db:
        await db.execute(delete(Prescription).where(Prescription.patient_ref.in_(refs)))
        await db.execute(delete(MedicalReport).where(MedicalReport.patient_ref.in_(refs)))
        await db.commit()


def at(day: int) -> datetime:
    return datetime(2026, 9, day, tzinfo=UTC)


async def add_prescriptions(*rows: dict[str, Any]) -> list[str]:
    """The Jest `record(overrides)` defaults, inserted."""
    ids = []
    async with sessionmaker()() as db:
        for overrides in rows:
            values: dict[str, Any] = {
                "tenant_id": TENANT,
                "prescription_id": "domain-record",
                "source_document_id": "source-record",
                "filename": "prescription.pdf",
                "source_mime_type": "application/pdf",
                "checksum": "checksum",
                "extracted_text": "",
                "medications": [],
                "investigations": [],
                "extraction_status": "EXTRACTED",
                "verification_status": "PENDING_VERIFICATION",
                "plan_revision": 1,
                "active_plan": False,
                "created_at": at(20),
                "updated_at": at(20),
                **overrides,
            }
            row = Prescription(**values)
            db.add(row)
            await db.flush()
            ids.append(str(row.id))
        await db.commit()
    return ids


async def load(rid: str) -> Prescription:
    async with sessionmaker()() as db:
        return (await db.execute(select(Prescription).where(Prescription.id == uuid.UUID(rid)))).scalar_one()


async def current(client: httpx.AsyncClient, p: Patient) -> dict[str, Any]:
    r = await client.get(f"/api/v1/sessions/{p.session_id}/prescriptions/current", headers=p.headers)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


DECISION_PATH = {"REJECTED": "reject", "NEEDS_RESUBMISSION": "request-clearer-image"}


# ==== src/prescriptions/prescription.service.spec.ts =====================================================


@pytest.mark.parametrize("status", ["VERIFIED", "REJECTED", "NEEDS_RESUBMISSION"])
async def test_persists_decision_without_firebase_or_push_table_access(
    client: httpx.AsyncClient, cleanup: list[str], monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    [rid] = await add_prescriptions({"patient_ref": p.ref})

    async def push_table_accessed(*_args: Any) -> None:
        raise AssertionError("push table accessed")

    for name in ("upsert_device", "disable_all", "active_devices", "add_deliveries"):
        monkeypatch.setattr(PushStore, name, push_table_accessed)
    assert push_notifications.firebase_app is None
    if status == "VERIFIED":
        body = {"medications": [{"medicationName": "Verified medicine"}], "investigations": []}
        r = await client.post(f"/api/v1/admin/prescriptions/{rid}/verify", headers=ADMIN, json=body)
    else:
        r = await client.post(
            f"/api/v1/admin/prescriptions/{rid}/{DECISION_PATH[status]}",
            headers=ADMIN,
            json={"reason": "Please check the app."},
        )
    assert r.status_code == 201, r.text
    assert r.json()["verificationStatus"] == status
    assert (await load(rid)).verification_status == status


@pytest.mark.parametrize("status", ["REJECTED", "NEEDS_RESUBMISSION"])
async def test_queues_a_push_only_inside_a_saved_decision_transaction(
    client: httpx.AsyncClient, cleanup: list[str], monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    [rid] = await add_prescriptions({"patient_ref": p.ref})
    queued: list[dict[str, Any]] = []
    wakes: list[int] = []

    async def enqueue(store: Any, record: Any) -> None:
        async with sessionmaker()() as other:  # not committed yet: the decision is still in its transaction
            outside = (
                await other.execute(select(Prescription.verification_status).where(Prescription.id == record.id))
            ).scalar_one()
        queued.append(
            {
                "store": store,
                "id": str(record.id),
                "tenantId": str(record.tenant_id),
                "patientRef": record.patient_ref,
                "verificationStatus": record.verification_status,
                "outside": outside,
            }
        )

    monkeypatch.setattr(push_notifications, "enqueue_prescription_decision", enqueue)
    monkeypatch.setattr(push_notifications, "wake", lambda: wakes.append(1))
    r = await client.post(
        f"/api/v1/admin/prescriptions/{rid}/{DECISION_PATH[status]}",
        headers=ADMIN,
        json={"reason": "Please review in the app."},
    )
    assert r.status_code == 201, r.text
    assert (await load(rid)).verification_status == status
    [call] = queued
    assert isinstance(call["store"], PushStore)
    assert (call["id"], call["tenantId"], call["patientRef"], call["verificationStatus"]) == (
        rid,
        str(TENANT),
        p.ref,
        status,
    )
    assert call["outside"] == "PENDING_VERIFICATION"
    assert wakes == [1]


async def test_returns_only_the_latest_current_patient_safe_reason_and_never_the_internal_note(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    other = f"mobile-user:{uuid.uuid4()}"
    cleanup.extend([p.ref, other])
    _, latest, _ = await add_prescriptions(
        {
            "patient_ref": p.ref,
            "patient_review_reason": "Old reason",
            "verification_status": "REJECTED",
            "created_at": at(18),
        },
        {
            "patient_ref": p.ref,
            "patient_review_reason": "Please upload the complete signed prescription.",
            "verification_note": "Internal fraud-screening note",
            "verification_status": "NEEDS_RESUBMISSION",
            "created_at": at(22),
        },
        {
            "patient_ref": other,
            "patient_review_reason": "Reason belonging to patient B",
            "verification_status": "REJECTED",
            "created_at": at(23),
        },
    )
    state = await current(client, p)
    submission = state["latestSubmission"]
    assert submission["id"] == latest
    assert submission["verificationStatus"] == "NEEDS_RESUBMISSION"
    assert submission["patientReviewReason"] == "Please upload the complete signed prescription."
    assert "verificationNote" not in submission
    assert "patient B" not in json.dumps(state)
    assert "fraud-screening" not in json.dumps(state)


async def test_keeps_the_existing_verified_plan_active_when_a_replacement_needs_resubmission(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    active, replacement = await add_prescriptions(
        {
            "patient_ref": p.ref,
            "verification_status": "VERIFIED",
            "active_plan": True,
            "plan_revision": 2,
            "verified_medications": [{"medicationName": "Existing verified medicine"}],
            "created_at": at(20),
        },
        {"patient_ref": p.ref, "plan_revision": 3, "created_at": at(23)},
    )
    # Jest uses an ASHA worker; the dev token here is CHO (both pass WorkerVerificationGuard).
    r = await client.post(
        f"/api/v1/admin/prescriptions/{replacement}/request-clearer-image",
        headers=ADMIN,
        json={"reason": "The full prescription is not visible.", "note": "Worker-only note"},
    )
    assert r.status_code == 201, r.text
    state = await current(client, p)
    a, b = await load(active), await load(replacement)
    assert (a.verification_status, a.active_plan, a.plan_revision) == ("VERIFIED", True, 2)
    assert (b.verification_status, b.active_plan, b.patient_review_reason, b.verification_note) == (
        "NEEDS_RESUBMISSION",
        False,
        "The full prescription is not visible.",
        "Worker-only note",
    )
    assert state["activePlan"]["id"] == active
    assert state["latestSubmission"]["id"] == replacement


async def test_stores_a_rejected_prescription_reason_separately_from_the_internal_worker_note(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    [rid] = await add_prescriptions({"patient_ref": p.ref, "created_at": at(23)})
    r = await client.post(
        f"/api/v1/admin/prescriptions/{rid}/reject",
        headers=ADMIN,
        json={"reason": "This image is not a valid prescription.", "note": "Internal review detail"},
    )
    assert r.status_code == 201, r.text
    state = await current(client, p)
    row = await load(rid)
    assert (row.verification_status, row.active_plan) == ("REJECTED", False)
    assert state["latestSubmission"]["patientReviewReason"] == "This image is not a valid prescription."
    assert "Internal review detail" not in json.dumps(state)


async def test_shows_only_selected_original_fields_for_the_current_patient_pending_extraction(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    other = f"mobile-user:{uuid.uuid4()}"
    cleanup.extend([p.ref, other])
    await add_prescriptions(
        {
            "patient_ref": p.ref,
            "verification_note": "Internal worker-only note",
            "extracted_text": "Private raw OCR text",
            "source_file": b"private image bytes",
            "medications": [
                {
                    "medicationName": "Telma 40",
                    "strength": "40 mg",
                    "frequency": "once daily",
                    "timing": None,
                    "confidence": "HIGH",
                    "instructions": "worker-unreviewed free text",
                }
            ],
            "investigations": [{"rawName": "HbA1c", "confidence": "LOW", "reason": "private extraction note"}],
        },
        {"patient_ref": other, "created_at": at(23), "medications": [{"medicationName": "Another patient medicine"}]},
    )
    state = await current(client, p)
    assert state["latestSubmission"]["extractedDetails"] == {
        "medications": [
            {"name": "Telma 40", "strength": "40 mg", "frequency": "once daily", "timing": None, "uncertain": False}
        ],
        "investigations": [{"name": "HbA1c", "uncertain": True}],
    }
    assert not re.search(
        r"Internal worker-only|Private raw OCR|private image bytes|worker-unreviewed|private extraction note|"
        r"Another patient medicine",
        json.dumps(state),
    )
    assert state["activePlan"] is None


async def test_preserves_review_required_uncertain_details_without_inventing_missing_fields(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    await add_prescriptions(
        {
            "patient_ref": p.ref,
            "extraction_status": "REVIEW_REQUIRED",
            "verification_status": "UNVERIFIED",
            "medications": [{"medicationName": "Partially legible medicine", "confidence": "LOW"}],
            "investigations": [{"rawName": "ECG", "confidence": "LOW"}],
        }
    )
    state = await current(client, p)
    assert state["latestSubmission"]["extractedDetails"] == {
        "medications": [
            {
                "name": "Partially legible medicine",
                "strength": None,
                "frequency": None,
                "timing": None,
                "uncertain": True,
            }
        ],
        "investigations": [{"name": "ECG", "uncertain": True}],
    }


@pytest.mark.parametrize("verification_status", ["REJECTED", "NEEDS_RESUBMISSION", "SUPERSEDED"])
async def test_does_not_expose_decided_extraction_as_current(
    client: httpx.AsyncClient, cleanup: list[str], verification_status: str
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    await add_prescriptions(
        {
            "patient_ref": p.ref,
            "verification_status": verification_status,
            "medications": [{"medicationName": "Unverified medicine"}],
            "patient_review_reason": "Please resubmit.",
        }
    )
    submission = (await current(client, p))["latestSubmission"]
    assert "extractedDetails" not in submission
    assert submission["patientReviewReason"] == (None if verification_status == "SUPERSEDED" else "Please resubmit.")


async def test_keeps_a_verified_and_actionable_while_b_extraction_is_pending(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    await add_prescriptions(
        {
            "patient_ref": p.ref,
            "verification_status": "VERIFIED",
            "active_plan": True,
            "verified_medications": [{"medicationName": "Verified A"}],
            "verified_investigations": [{"rawName": "ECG"}],
        },
        {
            "patient_ref": p.ref,
            "created_at": at(23),
            "medications": [{"medicationName": "Extracted B"}],
            "investigations": [{"rawName": "HbA1c"}],
        },
    )
    state = await current(client, p)
    assert state["activePlan"]["medications"] == [{"medicationName": "Verified A"}]
    assert state["activePlan"]["investigations"] == [{"rawName": "ECG"}]
    assert state["latestSubmission"]["extractedDetails"]["medications"][0]["name"] == "Extracted B"
    assert state["latestSubmission"]["extractedDetails"]["investigations"][0]["name"] == "HbA1c"
    assert "Extracted B" not in json.dumps(state["activePlan"])


# ---- beyond the Jest spec ----------------------------------------------------------------------------------


async def test_verify_supersedes_the_previous_active_plan(client: httpx.AsyncClient, cleanup: list[str]) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    previous, replacement = await add_prescriptions(
        {
            "id": uuid.UUID(hex="ff" + secrets.token_hex(15)),
            "patient_ref": p.ref,
            "verification_status": "VERIFIED",
            "active_plan": True,
            "plan_revision": 2,
            "verified_medications": [{"medicationName": "Old"}],
        },
        {"id": uuid.UUID(hex="00" + secrets.token_hex(15)), "patient_ref": p.ref, "created_at": at(23)},
    )
    body = {"medications": [{"medicationName": "New"}], "investigations": []}
    r = await client.post(f"/api/v1/admin/prescriptions/{replacement}/verify", headers=ADMIN, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["planRevision"] == 3 and r.json()["supersedesPrescriptionId"] == previous
    assert (await load(previous)).verification_status == "SUPERSEDED"


# ==== src/reports/medical-report.service.spec.ts (DB flows) ==============================================


async def consent_of(session_id: str) -> uuid.UUID:
    async with sessionmaker()() as db:
        return (
            await db.execute(select(Session.consent_artifact_id).where(Session.id == uuid.UUID(session_id)))
        ).scalar_one()


async def add_report(p: Patient, **overrides: Any) -> str:
    async with sessionmaker()() as db:
        values: dict[str, Any] = {
            "tenant_id": TENANT,
            "patient_ref": p.ref,
            "consent_artifact_id": await consent_of(p.session_id),
            "upload_consent_at": datetime.now(UTC),
            "filename": "report.pdf",
            "mime_type": "application/pdf",
            "checksum": "0" * 64,
            "source_file": b"%PDF- synthetic",
            "extracted_facts": {},
            "extraction_status": "EXTRACTED",
            "is_current": True,
            **overrides,
        }
        row = MedicalReport(**values)
        db.add(row)
        await db.commit()
        return str(row.id)


async def load_report(rid: str) -> MedicalReport:
    async with sessionmaker()() as db:
        return (await db.execute(select(MedicalReport).where(MedicalReport.id == uuid.UUID(rid)))).scalar_one()


def high_id() -> uuid.UUID:
    return uuid.UUID(hex="ff" + secrets.token_hex(15))


def low_id() -> uuid.UUID:
    return uuid.UUID(hex="00" + secrets.token_hex(15))


# SQLAlchemy flushes UPDATEs of one table in primary-key order. Giving the pending report the lower id makes it
# flip to isCurrent=true before the current one flips to false, which is what exposes the bug below every time.


def reports_url(p: Patient, suffix: str = "") -> str:
    return f"/api/v1/sessions/{p.session_id}/reports{suffix}"


async def test_requires_explicit_upload_consent_and_rejects_a_mismatched_file_signature(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    files = {"file": ("report.pdf", b"not a PDF", "application/pdf")}
    no = await client.post(reports_url(p), headers=p.headers, files=files, data={"report_consent": "false"})
    assert no.status_code == 400
    assert no.json()["error"]["detail"]["message"] == "REPORT_UPLOAD_CONSENT_REQUIRED"
    yes = await client.post(reports_url(p), headers=p.headers, files=files, data={"report_consent": "true"})
    assert yes.status_code == 400
    assert yes.json()["error"]["detail"]["message"] == "UNSUPPORTED_REPORT_FILE"
    assert (await client.get(reports_url(p), headers=p.headers)).json() == []


async def test_masks_previously_stored_unverified_image_values_in_api_and_chat_responses(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    rid = await add_report(
        p,
        mime_type="image/png",
        filename="old.png",
        category="BLOOD_GLUCOSE",
        extracted_facts={
            "reportName": "Sugar",
            "reportDate": None,
            "tests": [{"name": "Glucose", "value": "120", "unit": "mg/dL", "referenceRange": None}],
        },
    )
    detail = (await client.get(reports_url(p, f"/{rid}"), headers=p.headers)).json()
    assert detail["facts"]["tests"] == []
    assert detail["category"] is None
    # answerQuestion() half: group 6


async def test_masks_older_pdf_facts_without_provenance_while_retaining_original_file_access_and_history(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    original = b"%PDF- original synthetic report"
    rid = await add_report(
        p,
        category="HBA1C",
        source_file=original,
        extracted_facts={
            "reportName": "Old report",
            "reportDate": None,
            "tests": [{"name": "HbA1c", "value": "6.2", "unit": "%", "referenceRange": None}],
        },
    )
    detail = (await client.get(reports_url(p, f"/{rid}"), headers=p.headers)).json()
    assert detail["facts"]["tests"] == []
    assert detail["readingCompleteness"] == "NOT_VERIFIED"
    assert "स्रोत सत्यापित नहीं" in detail["explanation"]
    assert len((await client.get(reports_url(p), headers=p.headers)).json()) == 1
    source = await client.get(reports_url(p, f"/{rid}/source"), headers=p.headers)
    assert source.status_code == 200 and source.content == original
    # answerQuestion() half: group 6


async def test_replaces_only_the_owned_current_report_in_a_transaction(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p, other = await new_patient(client), await new_patient(client)
    cleanup.extend([p.ref, other.ref])
    foreign = await add_report(other, category="BLOOD_GLUCOSE")
    old = await add_report(p, id=high_id(), category="BLOOD_GLUCOSE")
    new = await add_report(
        p,
        id=low_id(),
        category="BLOOD_GLUCOSE",
        is_current=False,
        replacement_of=uuid.UUID(old),
        extracted_facts={"verification": "PDF_TEXT_LAYER_V1", "tests": []},
    )
    r = await client.post(reports_url(p, f"/{new}/confirm-replacement"), headers=p.headers)
    assert r.status_code == 201, r.text
    assert r.json()["isCurrent"] is True
    old_row, new_row, foreign_row = await load_report(old), await load_report(new), await load_report(foreign)
    assert old_row.is_current is False
    assert new_row.is_current is True and new_row.replacement_of is None
    assert foreign_row.is_current is True


async def test_permits_replacement_by_a_verified_ocr_image_but_not_an_old_unverified_image(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    old = await add_report(p, id=high_id(), category="BLOOD_GLUCOSE")
    new = await add_report(
        p,
        id=low_id(),
        category="BLOOD_GLUCOSE",
        mime_type="image/jpeg",
        filename="new.jpg",
        is_current=False,
        replacement_of=uuid.UUID(old),
        extracted_facts={"verification": "INDEPENDENT_OCR_V1", "tests": []},
    )
    ok = await client.post(reports_url(p, f"/{new}/confirm-replacement"), headers=p.headers)
    assert ok.status_code == 201 and ok.json()["isCurrent"] is True
    async with sessionmaker()() as db:
        row = (await db.execute(select(MedicalReport).where(MedicalReport.id == uuid.UUID(new)))).scalar_one()
        row.is_current, row.replacement_of, row.extracted_facts = False, uuid.UUID(old), {"tests": []}
        await db.commit()
    again = await client.post(reports_url(p, f"/{new}/confirm-replacement"), headers=p.headers)
    assert again.status_code == 400
    assert again.json()["error"]["detail"]["message"] == "REPORT_REPLACEMENT_NOT_PENDING"


async def test_does_not_return_a_different_patient_report_or_offer_a_clinical_conclusion(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p, other = await new_patient(client), await new_patient(client)
    cleanup.extend([p.ref, other.ref])
    theirs = await add_report(other)
    r = await client.get(reports_url(p, f"/{theirs}"), headers=p.headers)
    assert r.status_code == 404
    assert r.json()["error"]["detail"]["message"] == "REPORT_NOT_FOUND"
    # the answerQuestion() assertions (no clinical conclusion) are ported with group 6


async def test_keeps_a_patients_reports_available_after_a_new_valid_session_and_consent(
    client: httpx.AsyncClient, cleanup: list[str]
) -> None:
    p = await new_patient(client)
    cleanup.append(p.ref)
    rid = await add_report(p)
    second = Patient(p.headers, p.user_id, await new_session(client, p.headers))
    # Mobile sessions reuse the patient's pilot consent (ensure_mobile_pilot_consent), so the Jest 'consent-b' is the
    # same artefact here; the second session's own consent is still validated by _scope() on this call.
    assert second.session_id != p.session_id
    listed = await client.get(reports_url(second), headers=p.headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [rid]
