"""Group 7: src/escalation/escalation.service.spec.ts (old repo, reference commit bd54f35), ported case by case.

The repositories and AuditService mocks become a fake AsyncSession plus monkeypatched module functions
(`_find_scoped`, `log_event`) in app.modules.escalation.service.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.core.security.identity import HostIdentity
from app.modules.escalation import service
from app.modules.escalation.models import ClinicalEscalation

TENANT = "00000000-0000-0000-0000-000000000000"
IDENTITY = HostIdentity(partner_id="partner", tenant_id=TENANT, external_id="reviewer", scopes=[])


class FakeDb:
    """escalations.save(): the Python port mutates the loaded row and commits."""

    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, _obj: Any) -> None:
        return None


class SavingDb(FakeDb):
    """escalations.save / turns.save: records what was added and assigns the generated id on flush."""

    def __init__(self) -> None:
        super().__init__()
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()


def _turn(retention: bool) -> Any:
    from app.modules.chat.models import ConversationTurn

    return ConversationTurn(
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        session_id=uuid.uuid4(),
        subject_ref="synthetic:patient",
        speaker="self",
        conversation_retention_granted=retention,
    )


def _safety(rule_id: str, message: str, correlation_id: str) -> Any:
    from app.modules.safety.gate import SafetyResult

    return SafetyResult(
        status="ESCALATION_REQUIRED",
        rule_id=rule_id,
        rule_version="1.0",
        severity="HIGH",
        action="ESCALATE",
        patient_safe_message=message,
        correlation_id=correlation_id,
        language="en",
    )


async def test_persists_an_existing_high_severity_safety_escalation_as_an_open_t1_record_without_raw_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit_calls: list[dict[str, Any]] = []

    async def log_event(_db: Any, **kwargs: Any) -> None:
        audit_calls.append(kwargs)

    monkeypatch.setattr(service, "log_event", log_event)
    db = SavingDb()
    saved = await service.create_from_safety(
        db,  # type: ignore[arg-type]
        identity=IDENTITY,
        turn=_turn(True),
        safety=_safety("EMERGENCY_01", "Seek emergency care.", "corr-1"),
        sanitized_input_text="[REDACTED_PHONE]",
    )
    assert saved is not None and saved in db.added
    assert (saved.tier, saved.status, saved.rule_id, saved.sanitized_input_text) == (
        "T1",
        "OPEN",
        "EMERGENCY_01",
        "[REDACTED_PHONE]",
    )
    created = [c for c in audit_calls if c["action"] == "clinical_escalation_created"]
    assert created and "input" not in created[0]["details"]


async def test_keeps_the_input_unavailable_when_conversation_retention_is_not_granted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def log_event(_db: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(service, "log_event", log_event)
    saved = await service.create_from_safety(
        SavingDb(),  # type: ignore[arg-type]
        identity=IDENTITY,
        turn=_turn(False),
        safety=_safety("SELF_HARM_01", "Seek immediate help.", "corr-2"),
        sanitized_input_text="[REDACTED_PHONE]",
    )
    assert saved is not None and saved.sanitized_input_text is None


@pytest.mark.xfail(
    strict=True,
    reason="fails on old code too: review() never changes status (the case stays OPEN), the spec expects TRUE_POSITIVE",
)
async def test_records_a_review_outcome_and_its_operational_audit_event(monkeypatch: pytest.MonkeyPatch) -> None:
    escalation = ClinicalEscalation(
        id=uuid.uuid4(),
        tenant_id=uuid.UUID(TENANT),
        subject_ref_hash="subject-hash",
        correlation_id="corr-3",
        rule_id="EMERGENCY_01",
        tier="T1",
        status="OPEN",
        review_history=[],
    )

    async def find_scoped(_db: Any, _tenant: str, _id: str) -> ClinicalEscalation:
        return escalation

    audit_calls: list[dict[str, Any]] = []

    async def log_event(_db: Any, **kwargs: Any) -> None:
        audit_calls.append(kwargs)

    monkeypatch.setattr(service, "_find_scoped", find_scoped)
    monkeypatch.setattr(service, "log_event", log_event)
    saved = await service.review(
        FakeDb(), TENANT, str(escalation.id), IDENTITY, "TRUE_POSITIVE", "Reviewed operationally"
    )
    assert saved["status"] == "TRUE_POSITIVE"
    assert saved["reviewOutcome"] == "TRUE_POSITIVE"
    assert any(c["action"] == "clinical_escalation_reviewed" for c in audit_calls)
