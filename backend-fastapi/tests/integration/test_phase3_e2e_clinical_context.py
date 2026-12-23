"""Phase 3: test/clinical-context.e2e-spec.ts (Clinical Context Service) against the parity database.

The TS suite boots AppModule and calls ClinicalContextService.buildContext directly, with in-memory consent/audit
repositories (the rest of TypeORM mocked: every findOne is null). Here the service is wired exactly as the app wires
it (app/modules/clinical/service.py:clinical_context_service: real consent check, real audit log, the selected
IHealthRecordService = DevelopmentHealthRecordService since ABDM is off) on a parity-database session. Differences
forced by a real database:
- 'dev-consent-001' / 'dev-session-001' are not UUIDs; a real consent row stands in for the first, and a random UUID
  with no session row for the second (the TS session lookup returns null; a non-UUID id is a database error here and
  on the old code against a real database);
- audit events are read back from audit_events by a per-run correlation id and deleted afterwards.
Cases 20/21 replace IHealthRecordService.fetchRecords once, as the TS spies do.
Old-code run: as shipped, 16/28 fail on a harness bug (the mock DataSource has no getRepository(), so
DevelopmentHealthRecordService throws at development-health-record.service.ts:62 and every record query is
HEALTH_RECORD_UNAVAILABLE). With getRepository() added to the mock DataSource (findOne -> null, as an empty table
behaves) in an out-of-repo copy, 28/28 pass.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.config import Settings
from app.core.db import sessionmaker
from app.core.errors import HttpError
from app.modules.audit.service import AuditEvent
from app.modules.clinical.models import ClinicalContext, HealthRecordCategory
from app.modules.clinical.service import ClinicalContextService, clinical_context_service
from app.modules.consent.service import ConsentArtifact
from tests.integration.test_group6_specs_turns import TENANT

SUBJECT_ABHA_REF = "dev-subject-abha-ref-123"
HMAC_SECRET = "my-secret-key-123"
C = HealthRecordCategory


class ClinicalFixture:
    def __init__(self) -> None:
        self.run = secrets.token_hex(4)
        self.correlation_id = f"cc-{self.run}"
        self.session_id = str(uuid.uuid4())
        self.consents: list[uuid.UUID] = []

    async def consent(self, **overrides: Any) -> str:
        """makeActiveConsent(overrides)"""
        values: dict[str, Any] = {
            "tenant_id": TENANT,
            "subject_id": SUBJECT_ABHA_REF,
            "consent_version": "v1.0",
            "scopes": ["record_read", "conversation_retention"],
            "language": "hi",
            "delivery_mode": "digital",
            "retention_info": {},
            "status": "ACTIVE",
        } | overrides
        async with sessionmaker()() as db:
            consent = ConsentArtifact(**values)
            db.add(consent)
            await db.flush()
            consent_id = consent.id
            await db.commit()
        self.consents.append(consent_id)
        return str(consent_id)

    def request(self, consent_id: str, intent: str, **overrides: Any) -> dict[str, Any]:
        """makeRequest(intent, overrides)"""
        return {
            "sessionId": self.session_id,
            "tenantId": str(TENANT),
            "subjectAbhaRef": SUBJECT_ABHA_REF,
            "vdaConsentArtifactId": consent_id,
            "intent": intent,
            "correlationId": self.correlation_id,
        } | overrides

    async def build(self, request: dict[str, Any], patch: Any = None) -> ClinicalContext:
        """clinicalContextService.buildContext(request) on one DB session, committed whatever the outcome."""
        async with sessionmaker()() as db:
            service = clinical_context_service(db)
            if patch is not None:
                patch(service)
            try:
                return await service.build_context(request)  # type: ignore[arg-type]
            finally:
                await db.commit()

    async def audits(self) -> list[AuditEvent]:
        async with sessionmaker()() as db:
            return list(
                (
                    await db.execute(
                        select(AuditEvent)
                        .where(AuditEvent.correlation_id == self.correlation_id)
                        .order_by(AuditEvent.timestamp, AuditEvent.id)
                    )
                ).scalars()
            )

    async def cleanup(self) -> None:
        async with sessionmaker()() as db:
            await db.execute(delete(AuditEvent).where(AuditEvent.correlation_id == self.correlation_id))
            await db.execute(delete(ConsentArtifact).where(ConsentArtifact.id.in_(self.consents)))
            await db.commit()


@pytest.fixture
async def cx(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ClinicalFixture]:
    # The spec's process.env (AUDIT_HMAC_KEY_ID=v1, AUDIT_HMAC_SECRET=my-secret-key-123; ABDM off by default).
    monkeypatch.setattr(Settings, "audit_hmac_key_id", property(lambda self: "v1"))
    monkeypatch.setattr(Settings, "audit_hmac_secret", property(lambda self: HMAC_SECRET))
    monkeypatch.setattr(Settings, "abdm_enabled", property(lambda self: False))
    f = ClinicalFixture()
    yield f
    await f.cleanup()


async def ok(cx: ClinicalFixture, intent: str, **overrides: Any) -> ClinicalContext:
    consent_id = await cx.consent()
    return await cx.build(cx.request(consent_id, intent, **overrides))


async def consent_missing(cx: ClinicalFixture, request: dict[str, Any]) -> None:
    with pytest.raises(HttpError) as exc:
        await cx.build(request)
    assert "CONSENT_MISSING" in exc.value.message


RECORD_KEYS = ("medications", "prescriptions", "diagnoses", "labResults", "allergies")


def only(ctx: ClinicalContext, *present: str) -> None:
    for key in RECORD_KEYS:
        if key in present:
            assert key in ctx, key
        else:
            assert key not in ctx, key


async def test_cc_1_medication_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    only(ctx, "medications", "prescriptions")
    assert len(ctx["medications"]) > 0
    assert len(ctx["prescriptions"]) > 0


async def test_cc_2_prescription_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "PRESCRIPTION_QUERY")
    only(ctx, "medications", "prescriptions")


async def test_cc_3_lab_result_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "LAB_RESULT_QUERY")
    only(ctx, "labResults")
    assert len(ctx["labResults"]) > 0


async def test_cc_4_diagnosis_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "DIAGNOSIS_QUERY")
    only(ctx, "diagnoses")
    assert len(ctx["diagnoses"]) > 0


async def test_cc_5_allergy_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "ALLERGY_QUERY")
    only(ctx, "allergies")
    assert len(ctx["allergies"]) > 0


async def test_cc_6_unknown_intent(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "UNKNOWN")
    only(ctx)
    assert ctx["unavailableCategories"] == []


async def test_cc_7_general_health_query(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "GENERAL_HEALTH_QUERY")
    only(ctx)


async def test_cc_8_missing_record_read_scope(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent(scopes=["conversation_retention"])
    await consent_missing(cx, cx.request(consent_id, "MEDICATION_QUERY"))


async def test_cc_9_withdrawn_consent(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent(status="WITHDRAWN")
    await consent_missing(cx, cx.request(consent_id, "MEDICATION_QUERY"))


async def test_cc_10_expired_consent(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent(status="EXPIRED")
    await consent_missing(cx, cx.request(consent_id, "MEDICATION_QUERY"))


async def test_cc_11_tenant_isolation_placeholder(cx: ClinicalFixture) -> None:
    # placeholder in the TS suite (empty body) — "covered by 11b below", which does not exist
    pass


async def test_cc_12_subject_isolation(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent()
    await consent_missing(cx, cx.request(consent_id, "MEDICATION_QUERY", subjectAbhaRef="other-patient-abha-ref"))


async def test_cc_13_stale_medications_filtered(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    names = [m["medicationName"] for m in ctx["medications"]]
    assert "Paracetamol" not in names
    assert "Amlodipine" not in names
    assert "Metformin" in names


async def test_cc_14_duplicates_removed(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    refs = [m["sourceRef"] for m in ctx["medications"]]
    assert len(refs) == len(set(refs))


async def test_cc_15_subject_ref_is_hmac(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    assert ctx["subjectRef"] != SUBJECT_ABHA_REF
    assert len(ctx["subjectRef"]) == 64 and all(c in "0123456789abcdef" for c in ctx["subjectRef"])
    assert "dev-subject" not in ctx["subjectRef"]
    assert ctx["subjectRef"] == hmac.new(HMAC_SECRET.encode(), SUBJECT_ABHA_REF.encode(), hashlib.sha256).hexdigest()


async def test_cc_16_medication_source_ref_opaque(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    for med in ctx["medications"]:
        assert "abha" not in med["sourceRef"]
        assert "patient" not in med["sourceRef"]


async def test_cc_17_audit_events_on_success(cx: ClinicalFixture) -> None:
    await ok(cx, "MEDICATION_QUERY")
    actions = [e.action for e in await cx.audits()]
    for action in (
        "health_record_access_requested",
        "health_record_access_granted",
        "health_record_retrieved",
        "clinical_context_created",
    ):
        assert action in actions


async def test_cc_17b_access_denied_audit_on_consent_failure(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent(status="WITHDRAWN")
    with pytest.raises(HttpError):
        await cx.build(cx.request(consent_id, "MEDICATION_QUERY"))
    actions = [e.action for e in await cx.audits()]
    assert "health_record_access_requested" in actions
    assert "health_record_access_denied" in actions
    assert "health_record_retrieved" not in actions


async def test_cc_18_audit_details_no_clinical_values(cx: ClinicalFixture) -> None:
    await ok(cx, "MEDICATION_QUERY")
    events = await cx.audits()
    assert events
    for event in events:
        detail = json.dumps(event.details or {}, separators=(",", ":"), ensure_ascii=False)
        for value in ("Metformin", "Amlodipine", "Diabetes", "Hypertension", "HbA1c", "128", SUBJECT_ABHA_REF):
            assert value not in detail


async def test_cc_19_unknown_intent_empty_context(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "UNKNOWN")
    assert ctx["intent"] == "UNKNOWN"
    assert ctx["unavailableCategories"] == []
    assert ctx["partialResult"] is False
    assert ctx["sessionId"] == cx.session_id
    assert ctx["consentVersion"] == "v1.0"


async def test_cc_20_partial_provider_results(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent()

    async def partial(request: Any) -> Any:
        return {
            "bundles": [{"category": C.MEDICATION, "records": [], "partialResult": True, "fetchedAt": datetime.now()}],
            "unavailableCategories": [C.PRESCRIPTION],
            "providerErrorCodes": ["HIP_TIMEOUT"],
        }

    def patch(service: ClinicalContextService) -> None:
        service._health_records.fetch_records = partial  # type: ignore[method-assign]

    ctx = await cx.build(cx.request(consent_id, "MEDICATION_QUERY"), patch)
    assert ctx["partialResult"] is True
    assert C.PRESCRIPTION in ctx["unavailableCategories"]


async def test_cc_21_provider_failure_503(cx: ClinicalFixture) -> None:
    consent_id = await cx.consent()

    async def failing(request: Any) -> Any:
        raise RuntimeError("Simulated ABDM provider failure")

    def patch(service: ClinicalContextService) -> None:
        service._health_records.fetch_records = failing  # type: ignore[method-assign]

    with pytest.raises(HttpError) as exc:
        await cx.build(cx.request(consent_id, "MEDICATION_QUERY"), patch)
    assert exc.value.status == 503
    assert "HEALTH_RECORD_UNAVAILABLE" in exc.value.message


async def test_cc_22_audit_subject_hash_not_raw(cx: ClinicalFixture) -> None:
    await ok(cx, "DIAGNOSIS_QUERY")
    events = await cx.audits()
    assert events
    for event in events:
        assert event.subject_abha_ref_hash != SUBJECT_ABHA_REF
        assert len(event.subject_abha_ref_hash) == 64
        assert all(c in "0123456789abcdef" for c in event.subject_abha_ref_hash)


async def test_cc_23_intent_reflected(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "ALLERGY_QUERY")
    assert ctx["intent"] == "ALLERGY_QUERY"


async def test_cc_24_session_and_consent_version(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "MEDICATION_QUERY")
    assert ctx["sessionId"] == cx.session_id
    assert ctx["consentVersion"] == "v1.0"
    assert isinstance(ctx["retrievalTimestamp"], datetime)


async def test_cc_25_lab_and_investigation_combined(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "LAB_RESULT_QUERY")
    names = [r["testName"] for r in ctx["labResults"]]
    assert "HbA1c" in names
    assert "Fasting Blood Glucose" in names
    assert "ECG" in names
    assert "Complete Blood Count" not in names


async def test_cc_26_allergies_never_stale(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "ALLERGY_QUERY")
    assert len(ctx["allergies"]) == 2


async def test_cc_27_unrecognised_intent(cx: ClinicalFixture) -> None:
    ctx = await ok(cx, "SOME_FUTURE_INTENT")
    only(ctx)
