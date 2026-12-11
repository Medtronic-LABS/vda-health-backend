"""Shared fixtures. Unit tests never touch a real database, Redis or network."""

from __future__ import annotations

import os
from collections.abc import Iterator

import httpx
import pytest

from app.core.config import Settings, reset_settings

BASE_ENV = {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USERNAME": "postgres",
    "DB_PASSWORD": "password",
    "DB_DATABASE": "vda_health",
    "REDIS_HOST": "localhost",
    "REDIS_PORT": "6379",
    "MOBILE_AUTH_JWT_SECRET": "unit-test-secret",
    "DEV_AUTH_ENABLED": "true",
    "DEV_AUTH_TOKEN": "dev-token",
}


def make_settings(**overrides: str) -> Settings:
    return Settings(env_file="/nonexistent", environ={**BASE_ENV, **overrides})


@pytest.fixture(autouse=True)
def unit_settings() -> Settings:
    settings = make_settings()
    reset_settings(settings)
    yield settings
    reset_settings(None)


os.environ.setdefault("VDA_ENV_FILE", "/nonexistent")


def _offline(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"network disabled in tests: {request.url.host}", request=request)


@pytest.fixture(autouse=True)
def abdm_gateway_offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The ABDM gateway client never reaches the network in tests (it fails like an unreachable host, "fetch
    failed"); tests that exercise it install their own httpx.MockTransport. The process-wide
    AbdmHealthRecordService (token cache, transaction map) starts fresh in every test."""
    from app.modules.clinical import abdm_gateway
    from app.modules.clinical.health_records import reset_abdm_health_record_service

    client = httpx.AsyncClient(transport=httpx.MockTransport(_offline))
    monkeypatch.setattr(abdm_gateway, "http_client", lambda: client)
    reset_abdm_health_record_service()
    yield
    reset_abdm_health_record_service()
