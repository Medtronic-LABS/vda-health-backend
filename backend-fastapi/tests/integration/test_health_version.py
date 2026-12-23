"""GET /api/v1/health/version: the deployment check that tells the FastAPI backend from the NestJS one."""

from __future__ import annotations

import httpx


async def test_version_names_the_fastapi_backend(client: httpx.AsyncClient) -> None:
    res = await client.get("/api/v1/health/version")
    assert res.status_code == 200
    body = res.json()
    assert body["backend"] == "fastapi"
    assert body["python"].startswith("3.")
    assert set(body) == {"backend", "python", "fastapi", "commit", "databaseMigration", "startedAt"}


async def test_version_is_not_in_the_api_description(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/api/v1/docs-json")).json()["paths"]
    assert "/api/v1/health/version" not in paths
