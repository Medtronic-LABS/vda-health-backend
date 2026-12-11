"""Group 6: test/turns.e2e-spec.ts (Conversation Turn Lifecycle) ported to the in-process app on the parity database.

The TS suite boots AppModule with in-memory repositories, a mocked DataSource and a mocked RedisService. Here the
same rows are inserted into the parity database (as `setupValidSession` builds them) and the real Redis-backed
idempotency interceptor runs. Differences forced by a real database:
- the TS ids ('active-session-uuid', 'non-existent-uuid', 'cross-tenant-uuid') are not UUIDs; real UUIDs stand in,
  since a non-UUID id is a database error (500) in both backends;
- the TS idempotency tests write a record under `idempotency:session:<key>`; the interceptor (old and new) keys the
  cache by a scope hash, and fills it itself after the first response, so that manual write is not repeated here;
- cases 15/16 exercise the TS mock's emulation of the uq_session_idempotency / uq_session_turn constraints; here the
  real constraints are hit.
- the processor (IConversationProcessor.processTurn) is stubbed with the prototype reply the spec expects. The spec
  is about the TurnsService lifecycle; with the real processor and the development AI provider (no Gemini key in
  tests) both backends answer 503 PATIENT_RESPONSE_UNAVAILABLE, because the development provider's JSON reply
  `{response}` has no `summary` (development-ai.provider.ts:119-168 and the orchestrator's response contract).
  The orchestrator itself is covered by tests/unit/test_group6_specs_orchestrator.py.
Auth is the dev token, as in the TS suite (identity: dev-host-user, tenant 00000000-0000-0000-0000-000000000000).
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.core.db import sessionmaker
from app.modules.audit.service import AuditEvent
from app.modules.auth.models import Tenant
from app.modules.chat import turns
from app.modules.chat.models import ConversationTurn
from app.modules.consent.service import ConsentArtifact
from app.modules.sessions.models import Session

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000000")
EXTERNAL_ID = "dev-host-user"
AUTH = {"Authorization": "Bearer dev-token"}
PROTOTYPE = "Conversation processing is available in the prototype."


class Fixture:
    def __init__(self) -> None:
        self.sessions: list[uuid.UUID] = []
        self.consents: list[uuid.UUID] = []
        self.tenants: list[uuid.UUID] = []
        self.run = secrets.token_hex(4)

    def key(self, name: str) -> str:
        """Idempotency keys are unique per run: the interceptor caches replies in the shared parity Redis."""
        return f"{name}-{self.run}"

    async def setup_valid_session(
        self,
        scopes: list[str] | None = None,
        subject: str | None = None,
        external_id: str = EXTERNAL_ID,
        speaker: str = "self",
        **session_overrides: Any,
    ) -> tuple[ConversationTurn | Any, Session]:
        subject = subject or f"dev-subject-abha-ref-{secrets.token_hex(4)}"
        now = datetime.now(UTC)
        async with sessionmaker()() as db:
            consent = ConsentArtifact(
                tenant_id=TENANT,
                subject_id=external_id,
                consent_version="v1",
                scopes=scopes if scopes is not None else ["record_read", "conversation_retention"],
                language="en",
                delivery_mode="in-app",
                retention_info={"retention": "forever"},
                status="ACTIVE",
            )
            db.add(consent)
            await db.flush()
            session = Session(
                tenant_id=TENANT,
                external_id=external_id,
                subject_abha_ref=subject,
                speaker=speaker,
                consent_artifact_id=consent.id,
                status="ACTIVE",
                idle_expires_at=now + timedelta(minutes=30),
                absolute_expires_at=now + timedelta(hours=4),
                **session_overrides,
            )
            db.add(session)
            await db.flush()
            await db.refresh(session)
            await db.refresh(consent)
            await db.commit()
        self.sessions.append(session.id)
        self.consents.append(consent.id)
        return consent, session

    async def cross_tenant(self) -> uuid.UUID:
        """A second tenant row ('cross-tenant-uuid' in TS); sessions.tenantId is a foreign key."""
        async with sessionmaker()() as db:
            tenant = Tenant(name=f"Cross tenant (test {self.run})", domain=f"cross-{self.run}.test", status="ACTIVE")
            db.add(tenant)
            await db.flush()
            tenant_id = tenant.id
            await db.commit()
        self.tenants.append(tenant_id)
        return tenant_id

    async def update_session(self, session_id: uuid.UUID, **values: Any) -> None:
        async with sessionmaker()() as db:
            await db.execute(update(Session).where(Session.id == session_id).values(**values))
            await db.commit()

    async def update_consent(self, consent_id: uuid.UUID, **values: Any) -> None:
        async with sessionmaker()() as db:
            await db.execute(update(ConsentArtifact).where(ConsentArtifact.id == consent_id).values(**values))
            await db.commit()

    async def session(self, session_id: uuid.UUID) -> Session:
        async with sessionmaker()() as db:
            return (await db.execute(select(Session).where(Session.id == session_id))).scalar_one()

    async def turns(self, session_id: uuid.UUID) -> list[ConversationTurn]:
        async with sessionmaker()() as db:
            return list(
                (
                    await db.execute(
                        select(ConversationTurn)
                        .where(ConversationTurn.session_id == session_id)
                        .order_by(ConversationTurn.turn_number)
                    )
                ).scalars()
            )

    async def audits(self, entity_ids: list[str]) -> list[AuditEvent]:
        async with sessionmaker()() as db:
            return list((await db.execute(select(AuditEvent).where(AuditEvent.entity_id.in_(entity_ids)))).scalars())

    async def cleanup(self) -> None:
        async with sessionmaker()() as db:
            turn_ids = [
                str(t)
                for t in (
                    await db.execute(select(ConversationTurn.id).where(ConversationTurn.session_id.in_(self.sessions)))
                ).scalars()
            ]
            entity_ids = turn_ids + [str(s) for s in self.sessions] + [str(c) for c in self.consents]
            await db.execute(delete(AuditEvent).where(AuditEvent.entity_id.in_(entity_ids)))
            await db.execute(delete(ConversationTurn).where(ConversationTurn.session_id.in_(self.sessions)))
            await db.execute(delete(Session).where(Session.id.in_(self.sessions)))
            await db.execute(delete(ConsentArtifact).where(ConsentArtifact.id.in_(self.consents)))
            await db.execute(delete(Tenant).where(Tenant.id.in_(self.tenants)))
            await db.commit()


async def prototype_processor(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {
        "responseType": "text",
        "content": {"en": PROTOTYPE},
        "intent": "GENERAL_HEALTH_QUERY",
        "selectedAgent": "general-health-agent",
        "safetyStatus": "SAFE",
    }


@pytest.fixture
async def fx(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fixture]:
    monkeypatch.setattr(turns, "process_turn", prototype_processor)
    f = Fixture()
    yield f
    await f.cleanup()


async def post_turn(
    client: httpx.AsyncClient, session_id: Any, key: str, body: dict[str, Any], **headers: str
) -> httpx.Response:
    return await client.post(
        f"/api/v1/sessions/{session_id}/turns",
        headers=AUTH | {"Idempotency-Key": key} | headers,
        json=body,
    )


async def test_turn_1_valid_text_turn(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    initial_idle = session.idle_expires_at
    res = await post_turn(
        client,
        session.id,
        fx.key("turn-key-1"),
        {"input_text": "hello help", "speaker": "self", "subject_ref": session.subject_abha_ref},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["turn_number"] == 1
    assert body["response_type"] == "text"
    assert body["content"]["en"] == PROTOTYPE
    assert (await fx.session(session.id)).idle_expires_at > initial_idle
    rows = await fx.turns(session.id)
    assert len(rows) == 1
    assert rows[0].status == "COMPLETED"
    assert rows[0].input_text == "hello help"
    assert rows[0].conversation_retention_granted is True
    actions = {a.action for a in await fx.audits([str(session.id), str(rows[0].id)])}
    assert "turn_received" in actions
    assert "turn_processed" in actions


async def test_turn_2_unknown_session_404(client: httpx.AsyncClient, fx: Fixture) -> None:
    res = await post_turn(client, uuid.uuid4(), fx.key("turn-key-2"), {"input_text": "hello"})
    assert res.status_code == 404


async def test_turn_3_tenant_boundary(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    await fx.update_session(session.id, tenant_id=await fx.cross_tenant())
    res = await post_turn(client, session.id, fx.key("turn-key-3"), {"input_text": "hello"})
    assert res.status_code == 403


async def test_turn_4_closed_session(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    await fx.update_session(session.id, status="CLOSED")
    res = await post_turn(client, session.id, fx.key("turn-key-4"), {"input_text": "hello"})
    assert res.status_code == 403


async def test_turn_5_expired_session(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    await fx.update_session(session.id, idle_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    res = await post_turn(client, session.id, fx.key("turn-key-5"), {"input_text": "hello"})
    assert res.status_code == 410


async def test_turn_6_withdrawn_consent(client: httpx.AsyncClient, fx: Fixture) -> None:
    consent, session = await fx.setup_valid_session()
    await fx.update_consent(consent.id, status="WITHDRAWN")
    res = await post_turn(client, session.id, fx.key("turn-key-6"), {"input_text": "hello"})
    assert res.status_code == 403


async def test_turn_7_speaker_consistency(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    res = await post_turn(client, session.id, fx.key("turn-key-7"), {"input_text": "hello", "speaker": "assisted"})
    assert res.status_code == 400


async def test_turn_8_subject_consistency(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    res = await post_turn(
        client, session.id, fx.key("turn-key-8"), {"input_text": "hello", "subject_ref": "wrong-subject-ref"}
    )
    assert res.status_code == 403


async def test_turn_9_redacts_without_retention(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session(["record_read"])
    res = await post_turn(client, session.id, fx.key("turn-key-9"), {"input_text": "my raw health data"})
    assert res.status_code == 201, res.text
    assert res.json()["content"]["en"] == PROTOTYPE
    rows = await fx.turns(session.id)
    assert len(rows) == 1
    assert rows[0].input_text is None
    assert rows[0].output_text is None
    assert rows[0].conversation_retention_granted is False


async def test_turn_10_sequential_turn_numbers(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    res1 = await post_turn(client, session.id, fx.key("turn-key-10-1"), {"input_text": "turn 1"})
    res2 = await post_turn(client, session.id, fx.key("turn-key-10-2"), {"input_text": "turn 2"})
    assert res1.status_code == 201 and res2.status_code == 201
    assert res1.json()["turn_number"] == 1
    assert res2.json()["turn_number"] == 2


async def test_turn_11_idempotent_replay(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    key = fx.key("idem-key")
    res1 = await post_turn(client, session.id, key, {"input_text": "idem turn"})
    assert res1.status_code == 201
    res2 = await post_turn(client, session.id, key, {"input_text": "idem turn"})
    assert res2.status_code == 201
    assert res2.headers["x-idempotent-replay"] == "true"
    assert res2.json()["turn_number"] == 1


async def test_turn_12_idempotency_conflict(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    key = fx.key("idem-key-conflict")
    assert (await post_turn(client, session.id, key, {"input_text": "idem body 1"})).status_code == 201
    res = await post_turn(client, session.id, key, {"input_text": "different body content"})
    assert res.status_code == 409


async def test_turn_13_transaction_1_failure_rolls_back(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    original_idle = session.idle_expires_at
    res = await post_turn(client, session.id, fx.key("tx-fail-key"), {"input_text": "trigger-tx1-failure"})
    assert res.status_code == 500
    assert await fx.turns(session.id) == []
    assert (await fx.session(session.id)).idle_expires_at == original_idle


@pytest.mark.xfail(
    strict=True,
    reason="fails on old code too: retrying a REJECTED turn with the same Idempotency-Key returns 409 "
    "TURN_NOT_REPLAYABLE (src/conversations/turns.service.ts:405-415), not 201; the port keeps that",
)
async def test_turn_14_processor_failure_then_retry(
    client: httpx.AsyncClient, fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, session = await fx.setup_valid_session()
    real = turns.process_turn
    calls = {"n": 0}

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("LLM verification failed")
        return await real(*args, **kwargs)

    monkeypatch.setattr(turns, "process_turn", flaky)
    key = fx.key("retry-fail-key")
    assert (await post_turn(client, session.id, key, {"input_text": "process me"})).status_code == 500
    rows = await fx.turns(session.id)
    assert len(rows) == 1
    assert rows[0].status == "REJECTED"
    assert "LLM verification failed" in (rows[0].selected_agent or "")
    res = await post_turn(client, session.id, key, {"input_text": "process me"})
    assert res.status_code == 201
    assert res.json()["turn_number"] == 1
    rows = await fx.turns(session.id)
    assert len(rows) == 1
    assert rows[0].status == "COMPLETED"


def _turn(session_id: uuid.UUID, number: int, correlation: str, status: str, key: str | None) -> ConversationTurn:
    return ConversationTurn(
        session_id=session_id,
        turn_number=number,
        correlation_id=correlation,
        speaker="self",
        subject_ref="abha-1",
        response_type="text",
        latency=0,
        safety_status="SAFE",
        idempotency_key=key,
        status=status,
    )


async def test_turn_15_uq_session_idempotency(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    async with sessionmaker()() as db:
        db.add(_turn(session.id, 1, "corr-1", "COMPLETED", "shared-idem-key"))
        await db.commit()
    with pytest.raises(IntegrityError, match="uq_session_idempotency"):
        async with sessionmaker()() as db, db.begin():
            db.add(_turn(session.id, 2, "corr-2", "PROCESSING", "shared-idem-key"))


async def test_turn_16_uq_session_turn(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    async with sessionmaker()() as db:
        db.add(_turn(session.id, 5, "corr-1", "COMPLETED", None))
        await db.commit()
    with pytest.raises(IntegrityError, match="uq_session_turn"):
        async with sessionmaker()() as db, db.begin():
            db.add(_turn(session.id, 5, "corr-2", "PROCESSING", None))


async def test_turn_17_correlation_headers(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    correlation_id = f"test-trace-id-999-{fx.run}"
    res = await post_turn(
        client, session.id, fx.key("turn-key-corr"), {"input_text": "hello"}, **{"X-Correlation-Id": correlation_id}
    )
    assert res.status_code == 201, res.text
    assert res.headers["x-correlation-id"] == correlation_id
    assert res.json()["correlation_id"] == correlation_id
    rows = await fx.turns(session.id)
    processed = [a for a in await fx.audits([str(r.id) for r in rows]) if a.action == "turn_processed"]
    assert processed and processed[0].correlation_id == correlation_id


async def test_turn_18_absolute_expiry_unchanged(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    original_absolute = session.absolute_expires_at
    res = await post_turn(client, session.id, fx.key("absolute-exp-key"), {"input_text": "check absolute"})
    assert res.status_code == 201, res.text
    assert (await fx.session(session.id)).absolute_expires_at == original_absolute


async def test_turn_19_processing_started_at(client: httpx.AsyncClient, fx: Fixture) -> None:
    _, session = await fx.setup_valid_session()
    res = await post_turn(client, session.id, fx.key("started-at-key"), {"input_text": "record timestamp"})
    assert res.status_code == 201, res.text
    rows = await fx.turns(session.id)
    assert len(rows) == 1
    assert isinstance(rows[0].processing_started_at, datetime)
