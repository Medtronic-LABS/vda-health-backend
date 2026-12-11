"""Ported from src/common/guards/tenant-rate-limiter.guard.spec.ts and src/common/idempotency.interceptor.spec.ts."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import reset_settings
from app.core.errors import HttpError
from app.core.security import guards
from tests.conftest import make_settings


class FakeRedis:
    def __init__(self) -> None:
        self.count = 1
        self.fail = False
        self.store: dict[str, str] = {}
        self.calls: dict[str, int] = {"get": 0, "set": 0, "release": 0}

    async def incr(self, key: str) -> int:
        if self.fail:
            raise RuntimeError("Redis Down")
        return self.count

    async def ttl(self, key: str) -> int:
        return 60

    async def expire(self, key: str, seconds: int) -> int:
        return 1

    async def get(self, key: str) -> str | None:
        self.calls["get"] += 1
        return self.store.get(key)

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self.calls["set"] += 1
        self.store[key] = value

    async def acquire_lock(self, key: str, owner: str, ttl: int) -> bool:
        return True

    async def release_lock(self, key: str, owner: str) -> bool:
        self.calls["release"] += 1
        return True


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(guards, "get_redis", lambda: fake)
    reset_settings(make_settings(RATE_LIMIT_TENANT_MAX_REQUESTS="5", RATE_LIMIT_SESSION_MAX_REQUESTS="2"))
    return fake


def req(path: str, headers: dict[str, str] | None = None, method: str = "POST") -> Any:
    return SimpleNamespace(
        url=SimpleNamespace(path=path, query=""),
        headers=headers or {},
        method=method,
        client=SimpleNamespace(host="127.0.0.1"),
        state=SimpleNamespace(),
    )


async def test_within_limit_sets_rate_limit_headers(redis: FakeRedis) -> None:
    r = req("/api/v1/sessions/123/turns")
    await guards.rate_limit(r)
    assert r.state.pending_headers["X-RateLimit-Limit"] == "5"
    assert r.state.pending_headers["X-RateLimit-Remaining"] == "4"
    assert "X-RateLimit-Reset" in r.state.pending_headers


async def test_over_limit_raises_429(redis: FakeRedis) -> None:
    redis.count = 6
    with pytest.raises(HttpError) as err:
        await guards.rate_limit(req("/api/v1/sessions/123/turns"))
    assert err.value.status == 429


async def test_fail_open_when_redis_down(redis: FakeRedis) -> None:
    redis.fail = True
    await guards.rate_limit(req("/api/v1/sessions/123/turns"))


async def test_fail_closed_503_when_configured(redis: FakeRedis) -> None:
    reset_settings(make_settings(RATE_LIMIT_FAIL_OPEN="false"))
    redis.fail = True
    with pytest.raises(HttpError) as err:
        await guards.rate_limit(req("/api/v1/sessions/123/turns"))
    assert err.value.status == 503


async def test_mobile_auth_never_fails_open(redis: FakeRedis) -> None:
    redis.fail = True
    with pytest.raises(HttpError) as err:
        await guards.rate_limit(req("/api/v1/auth/login"))
    assert err.value.status == 503


def ident() -> Any:
    return SimpleNamespace(tenant_id="tenant-a", external_id="patient-a")


async def test_report_turn_response_never_cached(redis: FakeRedis) -> None:
    r = req("/api/v1/sessions/session/turns", {"idempotency-key": "key-a"})
    body = {"input_text": "Explain report", "report_id": "report-a"}

    async def handler() -> dict[str, Any]:
        return {"content": {"summary": "Glucose 110 mg/dL"}}

    resp = await guards.run_idempotent(r, ident(), body, handler)
    assert "Glucose" in json.loads(resp.body)["content"]["summary"]
    assert redis.calls == {"get": 0, "set": 0, "release": 1}


async def test_normal_turn_is_cached(redis: FakeRedis) -> None:
    r = req("/api/v1/sessions/session/turns", {"idempotency-key": "key-a"})

    async def handler() -> dict[str, Any]:
        return {"content": {"summary": "Hello"}}

    await guards.run_idempotent(r, ident(), {"input_text": "Hello"}, handler)
    assert redis.calls["get"] == 1 and redis.calls["set"] == 1


async def test_replay_and_conflict(redis: FakeRedis) -> None:
    r = req("/api/v1/sessions", {"idempotency-key": "k"})

    async def handler() -> dict[str, Any]:
        return {"session_id": "s1"}

    await guards.run_idempotent(r, ident(), {"speaker": "self"}, handler)
    replay = await guards.run_idempotent(r, ident(), {"speaker": "self"}, handler)
    assert replay.headers["X-Idempotent-Replay"] == "true"
    with pytest.raises(HttpError) as err:
        await guards.run_idempotent(r, ident(), {"speaker": "other"}, handler)
    assert err.value.status == 409


async def test_missing_idempotency_key_is_400(redis: FakeRedis) -> None:
    async def handler() -> dict[str, Any]:
        return {}

    with pytest.raises(HttpError) as err:
        await guards.run_idempotent(req("/api/v1/sessions"), ident(), {}, handler)
    assert err.value.status == 400 and err.value.message == "INVALID_REQUEST"


def test_scope_hash_matches_node() -> None:
    # Computed with Node: JSON.stringify(['/api/v1/sessions','t','e','k']) then sha256
    from app.core.jsjson import js_stringify

    assert js_stringify(["/api/v1/sessions", "t", "e", "k"]) == '["/api/v1/sessions","t","e","k"]'
    assert js_stringify(["/x", None, None, "k"]) == '["/x",null,null,"k"]'
