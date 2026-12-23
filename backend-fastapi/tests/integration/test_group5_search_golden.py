"""Golden parity for knowledge retrieval: calls app.modules.knowledge.retrieval.retrieve against the parity database
with the parameters of golden/knowledge/22..35 (GET /admin/knowledge/search) and compares with the recorded body.

The admin search controller maps its query string as: maxResults = limit ? parseInt(limit, 10) : 5,
minRelevanceScore = Number(minRelevanceScore) when given. latencyMs is wall-clock time and is not compared.
Every audit row the calls write is deleted again (the parity database is shared).
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete

from app.core import config, db
from app.core.jsjson import js_stringify
from app.modules.audit.service import AuditEvent
from app.modules.knowledge import retrieval
from parity.normalise import normalise
from tests.conftest import make_settings
from tests.integration.conftest import PARITY_ENV, _db_password

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "knowledge"
TENANT = "00000000-0000-0000-0000-000000000000"  # DEV_AUTH_TENANT_ID of the recording admin token

STEPS = [
    "22-search",
    "23-search-filters",
    "24-search-hindi",
    "25-search-low-threshold-1",
    pytest.param(
        "26-search-low-threshold-2",
        marks=pytest.mark.xfail(
            reason="ranks 'Parity Hypertension Note' (cac1b1a0), a document the recorded scenario creates in steps "
            "15-19 and deletes in step 31; it is not in vda_parity when this test runs alone",
            strict=False,
        ),
    ),
    "27-search-low-threshold-3",
    "28-search-low-threshold-4",
    "29-search-low-threshold-5",
    "30-search-empty",
    "35-search-after-reindex",
]


@pytest.fixture
async def parity_db(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    settings = make_settings(
        **PARITY_ENV, DB_PASSWORD=_db_password(), DB_USERNAME=os.environ.get("PARITY_DB_USER", "postgres")
    )
    config.reset_settings(settings)
    db.init_engine(settings)
    try:
        async with db.engine().connect():
            pass
    except Exception:
        await db.dispose_engine()
        pytest.skip("parity database not reachable")

    written: list[Any] = []

    async def tracking_audit(**kwargs: Any) -> None:
        from app.modules.audit.service import log_event

        async with db.sessionmaker()() as audit_db:
            written.append((await log_event(audit_db, **kwargs)).id)

    monkeypatch.setattr(retrieval, "_audit", tracking_audit)
    try:
        async with db.sessionmaker()() as session:
            yield session
    finally:
        if written:
            async with db.sessionmaker()() as cleanup:
                await cleanup.execute(delete(AuditEvent).where(AuditEvent.id.in_(written)))
                await cleanup.commit()
        await db.dispose_engine()


def _js_parse_int(value: str) -> float:
    import re

    m = re.match(r"^[\s]*([+-]?[0-9]+)", value)
    return float(int(m.group(1))) if m else float("nan")


def _comparable(body: dict[str, Any]) -> Any:
    return normalise({k: v for k, v in body.items() if k != "latencyMs"})


@pytest.mark.parametrize("step", STEPS)
async def test_search_matches_golden(parity_db: Any, step: str) -> None:
    record = json.loads((GOLDEN / f"{step}.json").read_text())
    params: dict[str, str] = record["request"]["params"]
    limit = params.get("limit")
    min_score = params.get("minRelevanceScore")
    result = await retrieval.retrieve(
        parity_db,
        params.get("query"),
        tenant_id=TENANT,
        domain=params.get("domain"),
        language=params.get("language"),
        max_results=_js_parse_int(limit) if limit else 5,
        min_relevance_score=float(min_score) if min_score else None,
    )
    actual = json.loads(js_stringify(result))
    assert isinstance(actual["latencyMs"], int)
    assert list(actual) == list(record["response"]["body"])
    assert _comparable(actual) == _comparable(record["response"]["body"])
