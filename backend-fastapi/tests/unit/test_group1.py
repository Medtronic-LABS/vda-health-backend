"""Ported from src/follow-ups/follow-up.service.spec.ts, src/audit/*.spec.ts, src/consent/consent.service.spec.ts,
src/tenants/tenant-isolation.spec.ts."""

from __future__ import annotations

import hashlib
import hmac
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.errors import HttpError
from app.core.tenant import enforce_tenant
from app.modules.follow_ups import service as fu
from app.modules.follow_ups.service import ClinicalFollowUpAttendance

TENANT = "00000000-0000-0000-0000-000000000001"
SESSION = "00000000-0000-0000-0000-000000000002"
REF = "synthetic:follow-up-test"
TODAY = "2026-09-08"


def day(offset: int) -> str:
    return (date.fromisoformat(TODAY) + timedelta(days=offset)).isoformat()


def record(**over: Any) -> dict[str, Any]:
    return {
        "id": "follow-up-test",
        "name": "Synthetic Follow-up Patient",
        "source": "synthetic",
        "timezone": "Asia/Kolkata",
        "clinicalProfile": {
            k: []
            for k in (
                "diagnoses",
                "medications",
                "labResults",
                "allergies",
                "prescriptions",
                "carePlans",
                "encounters",
                "scheduledEvents",
            )
        },
        **over,
    }


class FakeStore:
    def __init__(self) -> None:
        self.profile = record()
        self.session_row: Any = SimpleNamespace(id=SESSION, tenant_id=TENANT, subject_abha_ref=REF, external_id="ext")
        self.found: list[ClinicalFollowUpAttendance] = []
        self.prior_queue: list[ClinicalFollowUpAttendance | None] = []
        self.saved: list[ClinicalFollowUpAttendance] = []

    async def session(self, tenant_id: str, session_id: str) -> Any:
        return self.session_row

    async def patient(self, tenant_id: str, ref: str) -> dict[str, Any]:
        return self.profile

    async def records(self, tenant_id: str, ref: str) -> list[ClinicalFollowUpAttendance]:
        return self.found

    async def prior(self, tenant_id: str, ref: str, event_id: str) -> ClinicalFollowUpAttendance | None:
        return self.prior_queue.pop(0) if self.prior_queue else None

    async def save(self, rec: ClinicalFollowUpAttendance) -> None:
        self.saved.append(rec)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    monkeypatch.setattr(fu, "now", lambda: datetime.fromisoformat(f"{TODAY}T10:00:00+05:30"))
    return FakeStore()


def events(store: FakeStore, *evs: dict[str, Any]) -> None:
    store.profile["clinicalProfile"]["scheduledEvents"] = list(evs)


def attendance(event_id: str, status: str = "COMPLETED", due: str | None = None) -> ClinicalFollowUpAttendance:
    return ClinicalFollowUpAttendance(
        tenant_id=None,
        patient_ref=REF,
        event_id=event_id,
        due_date=date.fromisoformat(due or day(-1)),
        date_source="EXPLICIT",
        attendance_status=status,
    )


@pytest.mark.parametrize(("offset", "status"), [(0, "DUE_TODAY"), (1, "DUE_TOMORROW"), (7, "UPCOMING")])
async def test_lists_explicit_follow_ups_without_a_turn(store: FakeStore, offset: int, status: str) -> None:
    events(store, {"type": "CHECKUP", "title": "Blood pressure review", "dueDate": day(offset)})
    result = await fu.list_for_session(store, TENANT, SESSION)  # type: ignore[arg-type]
    assert len(result["followUps"]) == 1
    f = result["followUps"][0]
    assert (f["status"], f["dateSource"], f["attendanceStatus"]) == (status, "EXPLICIT", "PENDING")
    assert store.saved == []


@pytest.mark.parametrize(
    ("etype", "offset"), [("CLINICAL_REVIEW", 2), ("LAB_REVIEW", 3), ("CHECKUP", 6), ("MEDICATION_REVIEW", 7)]
)
async def test_explicit_types_inside_reminder_window(store: FakeStore, etype: str, offset: int) -> None:
    events(store, {"type": etype, "title": "Source-backed review", "dueDate": day(offset)})
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    assert (f["type"], f["status"], f["dateSource"]) == (etype, "UPCOMING", "EXPLICIT")


@pytest.mark.parametrize("offset", [8, -2])
async def test_hides_outside_window(store: FakeStore, offset: int) -> None:
    events(store, {"type": "CHECKUP", "title": "Review", "dueDate": day(offset)})
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_next_day_attendance_persists_only_its_answer(store: FakeStore) -> None:
    events(store, {"type": "CLINICAL_REVIEW", "title": "Diabetes review", "dueDate": day(-1), "condition": "Diabetes"})
    pending = await fu.list_for_session(store, TENANT, SESSION)  # type: ignore[arg-type]
    assert (
        pending["followUps"][0]["status"] == "ATTENDANCE_CHECK" and pending["followUps"][0]["requiresAttendanceCheck"]
    )
    resp = await fu.record_attendance(store, TENANT, SESSION, pending["followUps"][0]["id"], True)  # type: ignore[arg-type]
    assert resp["attendanceStatus"] == "COMPLETED"
    assert (
        len(store.saved) == 1 and store.saved[0].attendance_status == "COMPLETED" and store.saved[0].patient_ref == REF
    )


async def test_records_missed_review_without_adherence_dependency(store: FakeStore) -> None:
    events(store, {"type": "MEDICATION_REVIEW", "title": "Medication review", "dueDate": day(-1)})
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    resp = await fu.record_attendance(store, TENANT, SESSION, f["id"], False)  # type: ignore[arg-type]
    assert resp["attendanceStatus"] == "MISSED" and "care team" in resp["message"]
    assert store.saved[0].attendance_status == "MISSED"


async def test_duplicate_attendance_returns_original_result(store: FakeStore) -> None:
    events(store, {"type": "CHECKUP", "title": "Review", "dueDate": day(-1)})
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    store.prior_queue = [None, attendance(f["id"])]
    await fu.record_attendance(store, TENANT, SESSION, f["id"], True)  # type: ignore[arg-type]
    again = await fu.record_attendance(store, TENANT, SESSION, f["id"], True)  # type: ignore[arg-type]
    assert again["attendanceStatus"] == "COMPLETED" and len(store.saved) == 1


async def test_contradictory_duplicate_rejected(store: FakeStore) -> None:
    store.prior_queue = [attendance("cfu_existing", "COMPLETED")]
    with pytest.raises(HttpError) as err:
        await fu.record_attendance(store, TENANT, SESSION, "cfu_existing", False)  # type: ignore[arg-type]
    assert err.value.message == "FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED"


async def test_does_not_re_ask_after_response(store: FakeStore) -> None:
    events(store, {"type": "CHECKUP", "title": "Review", "dueDate": day(-1)})
    first = await fu.list_for_session(store, TENANT, SESSION)  # type: ignore[arg-type]
    store.found = [attendance(first["followUps"][0]["id"])]
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_derived_30_day_review_after_completed_encounter(store: FakeStore) -> None:
    store.profile["clinicalProfile"]["encounters"] = [{"type": "Hypertension", "status": "finished", "end": day(-29)}]
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    assert (f["type"], f["status"], f["dateSource"]) == ("CLINICAL_REVIEW", "DUE_TOMORROW", "DERIVED_30_DAY")


async def test_derived_review_beyond_window_hidden(store: FakeStore) -> None:
    store.profile["clinicalProfile"]["encounters"] = [{"type": "Hypertension", "status": "finished", "end": day(-21)}]
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_missed_follow_up_uses_care_plan_guidance(store: FakeStore) -> None:
    guidance = "Please contact your hypertension clinic to reschedule the review."
    events(store, {"type": "CHECKUP", "title": "Review", "dueDate": day(-1), "guidance": guidance})
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    assert (await fu.record_attendance(store, TENANT, SESSION, f["id"], False))["message"] == guidance  # type: ignore[arg-type]


async def test_explicit_event_beats_derived_review(store: FakeStore) -> None:
    store.profile["clinicalProfile"]["encounters"] = [{"type": "Hypertension", "status": "completed", "end": day(-29)}]
    events(store, {"type": "CLINICAL_REVIEW", "title": "Planned review", "dueDate": day(3)})
    result = (await fu.list_for_session(store, TENANT, SESSION))["followUps"]  # type: ignore[arg-type]
    assert len(result) == 1 and (result[0]["title"], result[0]["dateSource"]) == ("Planned review", "EXPLICIT")


async def test_no_derivation_from_uncompleted_or_invalid(store: FakeStore) -> None:
    store.profile["clinicalProfile"]["encounters"] = [
        {"type": "Review", "status": "planned", "end": day(-29)},
        {"type": "Review", "status": "completed", "end": "not-a-date"},
    ]
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_medication_duration_is_not_a_review(store: FakeStore) -> None:
    store.profile["clinicalProfile"]["medications"] = [{"name": "Metformin", "duration": "30 days", "status": "active"}]
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_medication_review_needs_source_date(store: FakeStore) -> None:
    events(
        store, {"type": "MEDICATION_REVIEW", "title": "Prescription review", "dueDate": day(2), "source": "CARE_PLAN"}
    )
    f = (await fu.list_for_session(store, TENANT, SESSION))["followUps"][0]  # type: ignore[arg-type]
    assert (f["type"], f["dateSource"]) == ("MEDICATION_REVIEW", "EXPLICIT")


async def test_malformed_dates_hidden(store: FakeStore) -> None:
    events(store, {"type": "CHECKUP", "title": "Invalid", "dueDate": "2026-02-31"})
    assert (await fu.list_for_session(store, TENANT, SESSION))["followUps"] == []  # type: ignore[arg-type]


async def test_patient_timezone_sets_date_boundary(store: FakeStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.profile = record(timezone="Pacific/Auckland")
    events(store, {"type": "CHECKUP", "title": "Timezone review", "dueDate": "2026-09-09"})
    monkeypatch.setattr(fu, "now", lambda: datetime.fromisoformat("2026-09-08T12:30:00+00:00"))
    result = await fu.list_for_session(store, TENANT, SESSION)  # type: ignore[arg-type]
    assert result["asOfDate"] == "2026-09-09" and result["followUps"][0]["status"] == "DUE_TODAY"


async def test_other_tenant_session_not_exposed(store: FakeStore) -> None:
    store.session_row = None
    with pytest.raises(HttpError) as err:
        await fu.list_for_session(store, "00000000-0000-0000-0000-000000000099", SESSION)  # type: ignore[arg-type]
    assert err.value.message == "SESSION_NOT_FOUND"


# ---- audit.service.spec.ts ----
from app.modules.audit import service as audit  # noqa: E402
from tests.conftest import make_settings  # noqa: E402


def test_hash_subject_consistent_and_hex() -> None:
    a, b = audit.hash_subject("patient-abha-ref"), audit.hash_subject("patient-abha-ref")
    assert a == b and a[1] == "v1" and len(a[0]) == 64 and all(c in "0123456789abcdef" for c in a[0])


def test_hash_subject_differs_by_input() -> None:
    assert audit.hash_subject("a")[0] != audit.hash_subject("b")[0]


def test_hash_matches_manual_hmac_and_fallbacks() -> None:
    from app.core.config import reset_settings

    reset_settings(make_settings(AUDIT_HMAC_SECRET="test-secret", AUDIT_HMAC_KEY_ID="k9"))
    expected = hmac.new(b"test-secret", b"abha-1", hashlib.sha256).hexdigest()
    assert audit.hash_subject("abha-1") == (expected, "k9")
    reset_settings(make_settings())
    digest, key = audit.hash_subject("abha-1")
    assert key == "v1" and digest == hmac.new(b"dev-hmac-secret-key-123", b"abha-1", hashlib.sha256).hexdigest()


class FakeDb:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        return None


async def test_log_event_hashes_subject_and_keeps_fields() -> None:
    db = FakeDb()
    ev = await audit.log_event(
        db,
        tenant_id="00000000-0000-0000-0000-000000000000",
        subject_abha_ref="patient-abha-ref",  # type: ignore[arg-type]
        acting_principal="user-ext-001",
        correlation_id="trace-abc-123",
        action="session_created",
        entity_name="session",
        entity_id="session-001",
        details={"locale": "hi"},
        speaker="PATIENT",
    )
    assert db.added == [ev]
    assert ev.subject_abha_ref_hash != "patient-abha-ref" and ev.hmac_key_id == "v1"
    assert (
        ev.acting_principal,
        ev.action,
        ev.entity_name,
        ev.entity_id,
        ev.details,
        ev.speaker,
        ev.correlation_id,
    ) == ("user-ext-001", "session_created", "session", "session-001", {"locale": "hi"}, "PATIENT", "trace-abc-123")


async def test_log_event_null_optionals() -> None:
    ev = await audit.log_event(
        FakeDb(),
        tenant_id="00000000-0000-0000-0000-000000000000",
        subject_abha_ref="x",  # type: ignore[arg-type]
        acting_principal="p",
        correlation_id="c",
        action="a",
        entity_name="e",
    )
    assert (ev.speaker, ev.entity_id, ev.details) == (None, None, None)


def test_dev_exporter_counts_and_flags_sensitive(caplog: pytest.LogCaptureFixture) -> None:
    rows = [audit.AuditEvent(details={"x": "Bearer abc"}), audit.AuditEvent(details={"y": 1})]
    assert audit._dev_export(rows) == (2, True)
    assert "Detected potential sensitive token" in caplog.text
    assert audit._dev_export([]) == (0, True)


# ---- consent.service.spec.ts ----
from app.modules.consent import service as consent  # noqa: E402


class ConsentDb:
    def __init__(self, row: Any) -> None:
        self.row = row

    async def execute(self, _query: Any) -> Any:
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)


def artifact(**over: Any) -> Any:
    return SimpleNamespace(
        **{
            "tenant_id": "t1",
            "subject_id": "s1",
            "status": "ACTIVE",
            "scopes": ["record_read", "conversation_retention"],
            **over,
        }
    )


@pytest.mark.parametrize("scopes", [None, ["record_read"], []])
async def test_valid_consent(scopes: list[str] | None) -> None:
    row = artifact()
    got = await consent.validate_consent(ConsentDb(row), "00000000-0000-0000-0000-00000000000a", "t1", "s1", scopes)  # type: ignore[arg-type]
    assert got is row


@pytest.mark.parametrize(
    ("row", "scopes"),
    [
        (None, None),
        (artifact(tenant_id="other"), None),
        (artifact(subject_id="other"), None),
        (artifact(status="WITHDRAWN"), None),
        (artifact(status="EXPIRED"), None),
        (artifact(scopes=["conversation_retention"]), ["record_read"]),
        (artifact(scopes=["record_read"]), ["record_read", "reminder_delivery"]),
    ],
)
async def test_consent_missing(row: Any, scopes: list[str] | None) -> None:
    with pytest.raises(HttpError) as err:
        await consent.validate_consent(ConsentDb(row), "00000000-0000-0000-0000-00000000000a", "t1", "s1", scopes)  # type: ignore[arg-type]
    assert err.value.status == 403 and err.value.message == "CONSENT_MISSING"


# ---- tenant-isolation.spec.ts ----
def test_tenant_added_to_empty_options() -> None:
    assert enforce_tenant("t", {})["where"] == {"tenantId": "t"}


def test_tenant_added_alongside_conditions() -> None:
    assert enforce_tenant("t", {"where": {"id": "e"}})["where"] == {"id": "e", "tenantId": "t"}


def test_tenant_added_to_each_condition() -> None:
    got = enforce_tenant("t", {"where": [{"status": "ACTIVE"}, {"status": "PENDING"}]})["where"]
    assert got == [{"status": "ACTIVE", "tenantId": "t"}, {"status": "PENDING", "tenantId": "t"}]
