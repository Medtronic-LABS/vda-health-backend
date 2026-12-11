"""Shared fixture: the app in-process against the parity database (vda_parity) and parity Redis (:6380)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import httpx
import pytest

from app.core import config, db, redis
from tests.conftest import make_settings

PARITY_ENV = {
    "DB_HOST": os.environ.get("PARITY_DB_HOST", "localhost"),
    "DB_PORT": os.environ.get("PARITY_DB_PORT", "5433"),
    "DB_DATABASE": "vda_parity",
    "REDIS_PORT": "6380",
    "MOBILE_AUTH_MAX_REQUESTS": "100000",
    "MOBILE_AUTH_TOKEN_TTL_SECONDS": "43200",
    "DEV_AUTH_WORKER_ROLE": "CHO",
    "VDA_ADMIN_PASSWORD": "it-admin-pass",
}


def _db_password() -> str:
    from dotenv import dotenv_values

    return os.environ.get("PARITY_DB_PASSWORD") or (dotenv_values(".env").get("DB_PASSWORD") or "")


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    settings = make_settings(
        **PARITY_ENV, DB_PASSWORD=_db_password(), DB_USERNAME=os.environ.get("PARITY_DB_USER", "postgres")
    )
    config.reset_settings(settings)
    db.init_engine(settings)
    r = redis.init_redis(settings)
    try:
        async with db.engine().connect():
            pass
        await r.ping()
    except Exception:
        await db.dispose_engine()
        pytest.skip("parity database/redis not reachable")
    from app.main import create_app

    app = create_app()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await r.close()
    await db.dispose_engine()
