"""Ported from src/redis/redis.spec.ts, src/observability/metrics.service.spec.ts, src/database/database.spec.ts."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import reset_settings
from app.core.redis import RedisService
from app.modules.observability.metrics import MetricsService
from tests.conftest import make_settings


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.eval_result = 1

    async def ping(self) -> bool:
        self.calls.append(("ping", (), {}))
        return True

    async def get(self, key: str) -> str:
        self.calls.append(("get", (key,), {}))
        return "value"

    async def set(self, *args: Any, **kwargs: Any) -> bool:
        self.calls.append(("set", args, kwargs))
        return True

    async def eval(self, *args: Any) -> int:
        self.calls.append(("eval", args, {}))
        return self.eval_result


@pytest.fixture
def svc() -> tuple[RedisService, FakeClient]:
    service = RedisService(make_settings(REDIS_PASSWORD="password"))
    fake = FakeClient()
    service.client = fake  # type: ignore[assignment]
    return service, fake


def test_redis_service_is_defined(svc: tuple[RedisService, FakeClient]) -> None:
    assert svc[0] is not None


async def test_ping(svc: tuple[RedisService, FakeClient]) -> None:
    assert await svc[0].ping() == "PONG"


async def test_get_key(svc: tuple[RedisService, FakeClient]) -> None:
    assert await svc[0].get("test-key") == "value"
    assert svc[1].calls[-1] == ("get", ("test-key",), {})


async def test_acquire_lock_with_owner_and_ttl(svc: tuple[RedisService, FakeClient]) -> None:
    assert await svc[0].acquire_lock("lock-key", "token-abc", 10) is True
    assert svc[1].calls[-1] == ("set", ("lock:lock-key", "token-abc"), {"ex": 10, "nx": True})


async def test_release_lock_uses_lua(svc: tuple[RedisService, FakeClient]) -> None:
    assert await svc[0].release_lock("lock-key", "token-abc") is True
    _name, args, _ = svc[1].calls[-1]
    assert 'redis.call("get", KEYS[1])' in args[0] and args[1:] == (1, "lock:lock-key", "token-abc")


async def test_increment_rate_limit_uses_lua(svc: tuple[RedisService, FakeClient]) -> None:
    svc[1].eval_result = 2
    assert await svc[0].increment_rate_limit("rate-key", 60) == 2
    _, args, _ = svc[1].calls[-1]
    assert 'redis.call("incr", KEYS[1])' in args[0] and args[1:] == (1, "ratelimit:rate-key", "60")


# metrics.service.spec.ts
def test_turn_metrics_prometheus_output() -> None:
    m = MetricsService()
    m.record_turn("MEDICATION_QUERY", "text", "SAFE", 120)
    out = m.prometheus_text()
    for s in (
        "vda_turns_total",
        'intent="MEDICATION_QUERY"',
        'response_type="text"',
        'safety_status="SAFE"',
        "vda_turn_duration_seconds",
    ):
        assert s in out
    assert 'vda_turn_duration_seconds_sum{status="success"} 0.1200' in out


def test_metrics_never_contain_pii() -> None:
    m = MetricsService()
    m.record_turn("user@example.com <script>alert(1)</script>", "text", "SAFE")
    out = m.prometheus_text()
    assert "user@example.com" not in out and "<script>" not in out


def test_safety_withheld_metric() -> None:
    m = MetricsService()
    m.record_safety_withheld("UNSAFE_MEDICATION")
    assert 'category="UNSAFE_MEDICATION"' in m.prometheus_text()


def test_disabled_metrics_still_render_defaults() -> None:
    reset_settings(make_settings(METRICS_ENABLED="false"))
    m = MetricsService()
    m.record_turn("MEDICATION_QUERY")
    out = m.prometheus_text()
    assert "vda_turns_total" in out and "MEDICATION_QUERY" not in out


def test_empty_metrics_match_recorded_old_output() -> None:
    import json
    from pathlib import Path

    golden = json.loads(Path("golden/observability/01-metrics.json").read_text())["response"]["body"]
    out = MetricsService().prometheus_text()
    # Line structure (HELP/TYPE/placeholder order) must match; counts differ with traffic.
    assert [ln for ln in out.splitlines() if ln.startswith("#")] == [
        ln for ln in golden.splitlines() if ln.startswith("#")
    ]


# database.spec.ts
def test_database_settings_and_models() -> None:
    from app.core.db import Base
    from app.modules.auth import models  # noqa: F401 - registers the tables

    s = make_settings()
    assert (s.db_host, s.db_port, s.db_pool_size) == ("localhost", 5432, 10)
    tables = Base.metadata.tables
    assert {"tenants", "mobile_users", "mobile_refresh_sessions"} <= set(tables)
    assert "tenantId" in tables["mobile_users"].c and "pinHash" in tables["mobile_users"].c
