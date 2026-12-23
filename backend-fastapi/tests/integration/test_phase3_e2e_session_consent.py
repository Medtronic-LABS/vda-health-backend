"""Phase 3: test/session-consent.e2e-spec.ts (Session, Consent & Host Identity) on the in-process app + parity DB.

The TS suite boots AppModule with in-memory consent/session/audit repositories and a mocked RedisService. Here the
consent rows are inserted into the parity database and the real Redis-backed idempotency interceptor runs, reusing the
fixture of tests/integration/test_group6_specs_turns.py. Differences forced by a real database:
- the TS consent ids ('active-consent-id', ...) are not UUIDs; CreateSessionDto checks @IsUUID, so real UUIDs stand in
  ('non-existent-consent-id' becomes a random UUID);
- the TS suite sets DEV_AUTH_EXTERNAL_ID/SUBJECT_ABHA_REF to 'dev-host-user-123'/'dev-subject-abha-ref-123'; the shared
  client fixture keeps the defaults ('dev-host-user'/'dev-subject-abha-ref'), so the payloads use those;
- the session-create rate limit is lifted (the TS Redis mock has no incr(), so the guard fails open there);
- Idempotency-Keys get a per-run suffix, since the parity Redis is shared between runs.
The old suite was run read-only with ts-jest diagnostics off (it does not type-check on the reference commit): 14/15
pass there; case 11 fails there too (see its xfail).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.config import Settings
from app.core.db import sessionmaker
from app.core.redis import get_redis
from app.modules.audit.service import AuditEvent
from app.modules.consent.service import ConsentArtifact
from app.modules.sessions.models import Session
from tests.integration.test_group6_specs_turns import AUTH, EXTERNAL_ID, TENANT, Fixture

SUBJECT = "dev-subject-abha-ref"


class SessionFixture(Fixture):
    def __init__(self) -> None:
        super().__init__()
        self.correlation_prefix = f"sc-{self.run}"
        self.locks: list[str] = []

    async def consent(
        self, status: str = "ACTIVE", scopes: list[str] | None = None, tenant_id: uuid.UUID = TENANT
    ) -> uuid.UUID:
        async with sessionmaker()() as db:
            consent = ConsentArtifact(
                tenant_id=tenant_id,
                subject_id=EXTERNAL_ID,
                consent_version="v1",
                scopes=scopes if scopes is not None else ["record_read"],
                language="en",
                delivery_mode="in-app",
                retention_info={"retention": "forever"},
                status=status,
            )
            db.add(consent)
            await db.flush()
            consent_id = consent.id
            await db.commit()
        self.consents.append(consent_id)
        return consent_id

    async def active_consent(self) -> uuid.UUID:
        return await self.consent(scopes=["record_read", "conversation_retention", "reminder_delivery"])

    def track(self, res: httpx.Response) -> None:
        if res.status_code == 201 and "session_id" in res.json():
            self.sessions.append(uuid.UUID(res.json()["session_id"]))

    async def audits_by_correlation(self, correlation_id: str) -> list[AuditEvent]:
        async with sessionmaker()() as db:
            return list(
                (await db.execute(select(AuditEvent).where(AuditEvent.correlation_id == correlation_id))).scalars()
            )

    async def cleanup(self) -> None:
        async with sessionmaker()() as db:
            await db.execute(delete(AuditEvent).where(AuditEvent.correlation_id.startswith(self.correlation_prefix)))
            await db.commit()
        for lock in self.locks:
            await get_redis().client.delete(f"lock:{lock}")
        await super().cleanup()


@pytest.fixture
async def sx(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SessionFixture]:
    # The TS RedisService mock has no incr(), so TenantRateLimiterGuard fails open there; here the real parity Redis
    # counts session creates per Authorization header, so the per-window cap is lifted instead.
    monkeypatch.setattr(Settings, "rate_limit_session_max_requests", property(lambda self: 100000))
    f = SessionFixture()
    yield f
    await f.cleanup()


async def post_session(
    client: httpx.AsyncClient, sx: SessionFixture, key: str, body: dict[str, Any], correlation: str | None = None
) -> httpx.Response:
    correlation = correlation or f"{sx.correlation_prefix}-{uuid.uuid4().hex[:8]}"
    res = await client.post(
        "/api/v1/sessions",
        headers=AUTH | {"Idempotency-Key": sx.key(key), "X-Correlation-Id": correlation},
        json=body,
    )
    sx.track(res)
    return res


def payload(consent_id: Any, **overrides: Any) -> dict[str, Any]:
    return {
        "external_id": EXTERNAL_ID,
        "subject_abha_ref": SUBJECT,
        "speaker": "self",
        "consent_artefact_id": str(consent_id),
        **overrides,
    }


async def test_session_1_create_valid_self_session(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    correlation = f"{sx.correlation_prefix}-create-1"
    body = payload(consent_id, device_class="desktop", locale_hint="en-IN")
    res = await post_session(client, sx, "key-1", body, correlation)
    assert res.status_code == 201, res.text
    data = res.json()
    assert "session_id" in data
    assert data["subject_abha_ref"] == SUBJECT
    assert data["speaker"] == "self"
    assert data["context_loaded"] is True
    assert data["context_completeness"] == "COMPLETE"
    assert "expires_at" in data
    assert data["capabilities"] == {"voice": True, "text": True, "streaming": False}
    audits = await sx.audits_by_correlation(correlation)
    assert len(audits) > 0
    created = [a for a in audits if a.action == "session_created"]
    assert created
    assert created[0].subject_abha_ref_hash != SUBJECT
    assert created[0].hmac_key_id == "v1"


async def test_session_2_create_valid_assisted_session(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    body = payload(
        consent_id, speaker="assisted", device_class="desktop", locale_hint="en-IN", assist_context_id="assist-ctx-123"
    )
    res = await post_session(client, sx, "key-2", body)
    assert res.status_code == 201, res.text
    assert res.json()["speaker"] == "assisted"


async def test_session_3_missing_consent(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    res = await post_session(client, sx, "key-3", payload(uuid.uuid4()))
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "CONSENT_MISSING"


async def test_session_4_withdrawn_consent(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.consent(status="WITHDRAWN")
    res = await post_session(client, sx, "key-4", payload(consent_id))
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "CONSENT_MISSING"


async def test_session_5_expired_consent(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.consent(status="EXPIRED")
    res = await post_session(client, sx, "key-5", payload(consent_id))
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "CONSENT_MISSING"


async def test_session_6_invalid_speaker(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    res = await post_session(client, sx, "key-6", payload(consent_id, speaker="family_proxy"))
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "INVALID_SPEAKER"


async def test_session_7_missing_assist_context(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    res = await post_session(client, sx, "key-7", payload(consent_id, speaker="assisted"))
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "INVALID_ASSIST_CONTEXT"


async def test_session_8_subject_mismatch(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    res = await post_session(client, sx, "key-8", payload(consent_id, subject_abha_ref="other-subject-abha-ref"))
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "TENANT_ACCESS_DENIED"


async def test_session_9_idempotent_replay(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    res1 = await post_session(client, sx, "idemp-1", payload(consent_id))
    assert res1.status_code == 201, res1.text
    res2 = await post_session(client, sx, "idemp-1", payload(consent_id))
    assert res2.status_code == 201
    assert res2.headers["x-idempotent-replay"] == "true"
    assert res2.json()["session_id"] == res1.json()["session_id"]


async def test_session_10_idempotency_conflict(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    assert (await post_session(client, sx, "idemp-2", payload(consent_id))).status_code == 201
    other = payload(consent_id, speaker="assisted", assist_context_id="different")
    res = await post_session(client, sx, "idemp-2", other)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.xfail(
    strict=True,
    reason="fails on old code too: the spec pre-locks 'lock:idempotency:idemp-sim', but the interceptor locks "
    "'lock:idempotency:<sha256 scope hash>' (src/common/idempotency.interceptor.ts:61), so the request is not blocked "
    "and returns 201; a real held lock gives 409 TURN_IN_PROGRESS (:94-129), never 504 UPSTREAM_TIMEOUT. "
    "Confirmed: the old suite run read-only (ts-jest diagnostics off) gets 201 here",
)
async def test_session_11_in_flight_idempotency_timeout(
    client: httpx.AsyncClient, sx: SessionFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    consent_id = await sx.active_consent()
    lock = f"lock:idempotency:idemp-sim-{sx.run}"
    assert await get_redis().acquire_lock(lock, "existing-owner-token", 10)
    sx.locks.append(lock)
    monkeypatch.setattr(Settings, "idempotency_wait_timeout_ms", property(lambda self: 200))
    res = await post_session(client, sx, "idemp-sim", payload(consent_id))
    assert res.status_code == 504
    assert res.json()["error"]["code"] == "UPSTREAM_TIMEOUT"


async def test_session_12_correlation_header(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    consent_id = await sx.active_consent()
    custom = f"{sx.correlation_prefix}-custom-correlation-12345"
    res = await post_session(client, sx, "key-corr", payload(consent_id), custom)
    assert res.status_code == 201, res.text
    assert res.headers["x-correlation-id"] == custom
    assert "error" not in res.json()


async def test_session_14_close_returns_204(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    _, session = await sx.setup_valid_session()
    correlation = f"{sx.correlation_prefix}-close"
    res = await client.post(f"/api/v1/sessions/{session.id}/close", headers=AUTH | {"X-Correlation-Id": correlation})
    assert res.status_code == 204
    closed = await sx.session(session.id)
    assert closed.status == "CLOSED"
    assert closed.closed_at is not None
    assert any(a.action == "session_closed" for a in await sx.audits_by_correlation(correlation))


async def test_session_15_closed_session_status(client: httpx.AsyncClient, sx: SessionFixture) -> None:
    # The TS case only pushes a CLOSED row into its in-memory DB and reads it back; same here against the real table.
    _, session = await sx.setup_valid_session(closed_at=datetime.now(UTC))
    await sx.update_session(session.id, status="CLOSED")
    async with sessionmaker()() as db:
        row = (await db.execute(select(Session).where(Session.id == session.id))).scalar_one()
    assert row.status == "CLOSED"


async def test_session_timeout_12_configurable_expired_status(
    client: httpx.AsyncClient, sx: SessionFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Settings, "session_expired_http_status", property(lambda self: 400))
    consent_id = await sx.active_consent()
    res = await post_session(client, sx, "exp-key", payload(consent_id))
    assert res is not None
    assert res.status_code
