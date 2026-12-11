"""Phase 3: test/phase-9-operationalization.e2e-spec.ts (metrics, health diagnostics, rate limiting, offline turns) on
the in-process app + parity database.

The TS suite boots AppModule (global prefix api/v1, /metrics excluded) with in-memory repositories, a mocked
DataSource and a mocked RedisService whose incr() is an in-memory counter reset before each test (ttl 60, expire 1),
and sets AI_PROVIDER_ENABLED=false and KNOWLEDGE_RAG_ENABLED=false, so the development AI provider answers. Here:
- the same two settings are patched in; the rate limiter runs with the old .env values (enabled, fail-open, tenant
  limit 100 per 60 s) and only Redis incr/ttl/expire are replaced by the spec's in-memory counter (the rest of the
  Redis traffic, idempotency included, uses the parity Redis);
- 'p9-active-session' / 'dev-consent-001' are not UUIDs; real rows stand in (identity dev-host-user-123 /
  dev-subject-abha-ref-123, as in the spec's environment), one session per test;
- Idempotency-Keys get a per-run suffix.
Old-code run: as shipped the suite needs the old .env (MOBILE_AUTH_JWT_SECRET/AUDIT_HMAC_SECRET); with its non-secret
values and a dummy audit secret in the environment (no change to the old repo, AI keys blank, outbound network
blocked) 7/10 pass; 6, 8 and 10 fail there and fail here the same way (see the xfail reasons).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.redis import get_redis
from tests.integration.test_group6_specs_turns import post_turn
from tests.integration.test_phase3_e2e_session_consent import SessionFixture

DEV_EXTERNAL_ID = "dev-host-user-123"
SUBJECT_ABHA_REF = "dev-subject-abha-ref-123"


class P9Fixture(SessionFixture):
    def __init__(self) -> None:
        super().__init__()
        self.counters: dict[str, int] = {}
        self.next_incr: list[int] = []

    async def incr(self, key: str) -> int:
        """mockRedisService.incr (in-memory counter; mockResolvedValueOnce values go first)."""
        if self.next_incr:
            return self.next_incr.pop(0)
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def new_session(self) -> Any:
        _, session = await self.setup_valid_session(
            subject=SUBJECT_ABHA_REF, external_id=DEV_EXTERNAL_ID, speaker="PATIENT"
        )
        return session


@pytest.fixture
async def p9(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[P9Fixture]:
    flags: dict[str, Any] = {
        "ai_provider_enabled": False,
        "knowledge_rag_enabled": False,
        "abdm_enabled": False,
        "rate_limit_enabled": True,
        "rate_limit_fail_open": True,
        "rate_limit_tenant_max_requests": 100,
        "rate_limit_window_seconds": 60,
        "dev_auth_external_id": DEV_EXTERNAL_ID,
        "dev_auth_subject_abha_ref": SUBJECT_ABHA_REF,
    }
    for name, value in flags.items():
        monkeypatch.setattr(Settings, name, property(lambda self, v=value: v))
    f = P9Fixture()
    redis = get_redis()

    async def ttl(key: str) -> int:
        return 60

    async def expire(key: str, seconds: int) -> int:
        return 1

    monkeypatch.setattr(redis, "incr", f.incr)
    monkeypatch.setattr(redis, "ttl", ttl)
    monkeypatch.setattr(redis, "expire", expire)
    yield f
    await f.cleanup()


async def turn(client: httpx.AsyncClient, p9: P9Fixture, session_id: Any, name: str, text: str) -> httpx.Response:
    return await post_turn(
        client,
        session_id,
        p9.key(f"idemp-p9-{name}"),
        {"input_text": text, "speaker": "PATIENT", "subject_ref": SUBJECT_ABHA_REF},
        **{"X-Correlation-Id": f"{p9.correlation_prefix}-{name}"},
    )


def old_fails(what: str) -> Any:
    return pytest.mark.xfail(
        strict=True,
        reason=f"fails on old code too: {what} (confirmed by a read-only offline run of the old suite)",
    )


DEV_503 = (
    "a greeting turn with the development AI provider is 503 (PATIENT_RESPONSE_UNAVAILABLE, reported as "
    "RATE_LIMITER_UNAVAILABLE): the provider's {response} reply has no summary, so the orchestrator's patient-response "
    "contract check fails (src/ai/orchestration/ai-orchestrator.service.ts:4074-4091), never 201"
)


async def test_p9_1_metrics_prometheus_format(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    res = await client.get("/metrics")
    assert res.status_code == 200
    assert "vda_turns_total" in res.text
    assert "vda_turn_duration_seconds" in res.text
    assert "vda_safety_withheld_total" in res.text


async def test_p9_2_metrics_no_pii(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    res = await client.get("/metrics")
    assert res.status_code == 200
    assert "dev-subject-abha-ref-123" not in res.text
    assert "dev-host-user-123" not in res.text
    assert "patient@example.com" not in res.text


async def test_p9_3_liveness(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    res = await client.get("/api/v1/health/liveness")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert "uptimeSeconds" in res.json()


async def test_p9_4_readiness(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    res = await client.get("/api/v1/health/readiness")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["services"]["database"] == "healthy"
    assert body["services"]["redis"] == "healthy"
    assert body["services"]["abdm_provider"] == "development_fixture"


async def test_p9_5_health_backward_compatible(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    res = await client.get("/api/v1/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


@old_fails(DEV_503 + "; the X-RateLimit headers themselves are set (asserted below the xfail line)")
async def test_p9_6_rate_limit_headers(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    session = await p9.new_session()
    res = await turn(client, p9, session.id, "headers", "नमस्ते")
    # As on the old code: the headers are present even on the 503.
    assert "x-ratelimit-limit" in res.headers
    assert "x-ratelimit-remaining" in res.headers
    assert "x-ratelimit-reset" in res.headers
    assert res.status_code == 201


async def test_p9_7_rate_limit_enforced(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    session = await p9.new_session()
    p9.next_incr.append(999)  # mockRedisService.incr.mockResolvedValueOnce(999)
    res = await turn(client, p9, session.id, "limit", "दवाइयों के बारे में बताओ")
    assert res.status_code == 429
    assert res.json()["error"]["code"] == "TOO_MANY_REQUESTS"
    assert res.json()["error"]["patient_safe_message"]["hi"] is not None


@old_fails(
    "the five concurrent greeting turns are 503 (" + DEV_503 + "), not 201/429; on the old harness two of them also "
    "die with ECONNRESET"
)
async def test_p9_8_concurrent_turns(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    session = await p9.new_session()
    responses = await asyncio.gather(*(turn(client, p9, session.id, f"conc-{i}", f"नमस्ते {i}") for i in range(5)))
    assert len(responses) == 5
    for res in responses:
        assert res.status_code in (201, 429)


async def test_p9_9_abdm_disabled_fallback(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    session = await p9.new_session()
    res = await turn(client, p9, session.id, "abdm-fallback", "मेरी दवाइयां बताओ")
    assert res.status_code == 201, res.text
    assert res.json()["content"] is not None
    assert res.json()["selected_agent"] == "medication-agent"


@old_fails(
    "the lab-report question is answered by the deterministic authority-boundary reply (selected_agent "
    "'authority-boundary', intent LAB_RESULT_QUERY): content has no lab_results"
)
async def test_p9_10_full_clinical_turn(client: httpx.AsyncClient, p9: P9Fixture) -> None:
    session = await p9.new_session()
    res = await turn(client, p9, session.id, "full-clinical", "मेरी लैब रिपोर्ट में क्या आया है?")
    assert res.status_code == 201, res.text
    assert res.json()["intent"] == "LAB_RESULT_QUERY"
    assert "lab_results" in res.json()["content"]
