"""Group 6: ASHA education against the OLD compiled service on 597 cases (every chat input x3 languages, plus 12
education questions x8 model replies covering each rejection path). Both run with the same stubbed database row,
retrieval results, model replies and judge; the answer AND the sequence of retrieval/model calls must match.
Fixture: tests/fixtures/asha_education_old_backend.json (Node)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from app.core.jsjson import js_stringify
from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateResult, ProviderHealth
from app.modules.chat import asha

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "asha_education_old_backend.json").read_text(encoding="utf-8")
)
CHUNKS = [
    {
        "chunkId": "c1",
        "documentId": "d1",
        "documentVersion": "1",
        "content": "Eat less salt. Walk 30 minutes daily. Avoid tobacco.",
        "metadata": {"page": 3},
    },
    {
        "chunkId": "c2",
        "documentId": "d1",
        "documentVersion": "1",
        "content": "Diabetes diet: whole grains.",
        "metadata": None,
    },
]
MODULE_ROW = {"id": "d1", "title": "ASHA NCD", "version": "1", "source": "x", "chunks": "2", "embeddings": "2"}


class _Rows:
    def mappings(self) -> _Rows:
        return self

    def all(self) -> list[dict[str, Any]]:
        return [MODULE_ROW]


class _Db:
    async def execute(self, *args: Any, **kwargs: Any) -> _Rows:
        return _Rows()


class _NoAudit:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


@pytest.mark.parametrize("item", CASES, ids=lambda i: f"{i['case']['lang']}:{i['case']['q'][:30]}")
async def test_asha_education_matches_old_backend(item: dict[str, Any]) -> None:
    c = item["case"]
    calls: list[list[Any]] = []

    async def fake_retrieve(db: Any, query: str, **options: Any) -> dict[str, Any]:
        calls.append(["retrieve", query, options["language"], options["document_id"]])
        return {"matchedChunks": [] if re.search("zzz", query) else CHUNKS}

    class Provider:
        async def health_check(self) -> ProviderHealth:
            return ProviderHealth("AVAILABLE")

        async def generate(self, prompt: str, options: Any) -> GenerateResult:
            calls.append(["gen", options.telemetry_label, len(prompt.encode("utf-16-le")) // 2])
            if options.telemetry_label == "ASHA_ENGLISH_RETRIEVAL_QUERY":
                query = ("diabetes diet " + " ".join(re.findall(r"[0-9]+", prompt))).strip()
                return GenerateResult(text="", json={"query": query}, provider="g", model="m")
            try:
                parsed = json.loads(c["reply"])
            except ValueError:
                parsed = None
            return GenerateResult(text=c["reply"], json=parsed, provider="g", model="m")

    async def judge(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"passed": True, "clinicalViolationDetected": False, "unsupportedClaims": []}

    async def no_log(*args: Any, **kwargs: Any) -> None:
        return None

    identity = HostIdentity(
        partner_id="p", tenant_id="00000000-0000-0000-0000-000000000000", external_id="e", preferred_language="hi"
    )
    with (
        mock.patch.object(asha, "retrieve", fake_retrieve),
        mock.patch.object(asha, "ai_provider", lambda: Provider()),
        mock.patch.object(asha.verification, "evaluate_turn", judge),
        mock.patch.object(asha, "log_event", no_log),
        mock.patch.object(asha, "sessionmaker", lambda: lambda: _NoAudit()),
    ):
        result = await asha.maybe_answer(_Db(), c["q"], identity, "c", c["lang"])  # type: ignore[arg-type]
    assert {"r": json.loads(js_stringify(result)), "calls": calls} == item["expected"]
