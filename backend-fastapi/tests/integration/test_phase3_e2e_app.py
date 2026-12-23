"""Phase 3: test/app.e2e-spec.ts (AppController) on the in-process app.

The TS test app has no global prefix (main.ts sets it, Test.createTestingModule does not), so its GET / is GET /api/v1
here. Passes on the old code (suite run read-only with ts-jest diagnostics off).
"""

from __future__ import annotations

import httpx


async def test_app_root_get(client: httpx.AsyncClient) -> None:
    res = await client.get("/api/v1")
    assert res.status_code == 200
    assert res.text == "Hello World!"
