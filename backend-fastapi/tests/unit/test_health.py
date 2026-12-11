"""Ported from src/app.controller.spec.ts and src/health/health-diagnostics.service.spec.ts."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.modules.health import router as health


class FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def ping(self) -> str:
        if self.fail:
            raise RuntimeError("Redis Down")
        return "PONG"


@pytest.fixture
def deps(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state = {"db_fail": False, "redis": FakeRedis()}

    async def fake_check() -> tuple[str, str]:
        db = "unhealthy" if state["db_fail"] else "healthy"
        try:
            await state["redis"].ping()
            redis = "healthy"
        except RuntimeError:
            redis = "unhealthy"
        return db, redis

    monkeypatch.setattr(health, "_check", fake_check)
    health._readiness_cache.update(value=None, at=0.0)
    return state


def body(resp: Any) -> dict[str, Any]:
    return json.loads(resp.body)  # type: ignore[no-any-return]


# app.controller.spec.ts
async def test_health_ok_200_when_db_and_redis_healthy(deps: dict[str, Any]) -> None:
    resp = await health.health()
    assert resp.status_code == 200
    assert body(resp) == {"status": "ok", "services": {"database": "healthy", "redis": "healthy"}}


async def test_health_degraded_200_when_redis_unhealthy(deps: dict[str, Any]) -> None:
    deps["redis"] = FakeRedis(fail=True)
    resp = await health.health()
    assert resp.status_code == 200
    assert body(resp)["status"] == "degraded"
    assert body(resp)["services"] == {"database": "healthy", "redis": "unhealthy"}


async def test_health_unhealthy_503_when_database_unhealthy(deps: dict[str, Any]) -> None:
    deps["db_fail"] = True
    resp = await health.health()
    assert resp.status_code == 503
    assert body(resp)["services"] == {"database": "unhealthy", "redis": "healthy"}


# health-diagnostics.service.spec.ts
async def test_liveness_returns_ok_uptime_and_timestamp() -> None:
    b = body(await health.liveness())
    assert b["status"] == "ok" and b["uptimeSeconds"] >= 0 and b["timestamp"].endswith("Z")


async def test_readiness_ok_when_db_and_redis_healthy(deps: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import config
    from tests.conftest import make_settings

    config.reset_settings(make_settings(HEALTH_CACHE_TTL_MS="1"))
    b = body(await health.readiness())
    assert b["status"] == "ok"
    assert b["services"] == {"database": "healthy", "redis": "healthy", "abdm_provider": "development_fixture"}


async def test_readiness_degraded_when_redis_fails_but_db_passes(deps: dict[str, Any]) -> None:
    deps["redis"] = FakeRedis(fail=True)
    b = body(await health.readiness())
    assert b["status"] == "degraded" and b["services"]["redis"] == "unhealthy"


async def test_readiness_unhealthy_503_when_db_fails(deps: dict[str, Any]) -> None:
    deps["db_fail"] = True
    resp = await health.readiness()
    assert resp.status_code == 503 and body(resp)["services"]["database"] == "unhealthy"
