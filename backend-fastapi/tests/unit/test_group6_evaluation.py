"""Group 6: RagEvaluationService (src/evaluation/rag-evaluation.service.ts) against the OLD compiled service.

The fixture (made in Node from Backend/dist with stubbed repository, retrieval, data source, safety gate and RAGAS
judge) holds 220 cases: 60 runControlled scenarios (random retrieval results; real/absent/always-safe safety gate;
absent/passing/failing/throwing judge; 3 relevance thresholds; one result without matchedChunks, which throws), 80
direct recordRetrieval calls, 60 dashboard computations over random trace sets and 20 adminSummary runs. Results and
the full sequence of dependency calls (saves, finds, retrievals, judge calls, SQL) must be JSON-identical.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from app.core.jsjson import UNDEFINED, js_stringify
from app.modules.evaluation import service as evaluation
from app.modules.evaluation.service import RagEvaluationService

_DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "evaluation_old_backend.json").read_text(encoding="utf-8")
)
CASES: list[dict[str, Any]] = _DATA["cases"]

_OPTION_NAMES = {"tenant_id": "tenantId", "max_results": "maxResults"}
_RECORD_ARGS = {
    "tenantId": "tenant_id",
    "query": "query",
    "result": "result",
    "normalizedQuery": "normalized_query",
    "intent": "intent",
    "agent": "agent",
    "language": "language",
    "domain": "domain",
    "state": "state",
    "response": "response",
    "contextPrecision": "context_precision",
    "contextRecall": "context_recall",
    "faithfulness": "faithfulness",
    "answerRelevancy": "answer_relevancy",
}


class FakeStore:
    """The Node stubs: create = shallow copy; save assigns trace-N / a fixed createdAt / column defaults."""

    def __init__(self, calls: list[Any], find_rows: list[Any], count_rows: list[Any]) -> None:
        self.calls, self.find_rows, self.count_rows, self.n = calls, find_rows, count_rows, 0

    async def save(self, values: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(["save", json.loads(js_stringify(values))])
        self.n += 1
        entity = {**values, "id": f"trace-{self.n}", "createdAt": "2026-01-01T00:00:00.000Z"}
        for key, default in (("retrievedChunkCount", 0), ("retrievalLatencyMs", 0), ("sources", []), ("chunks", [])):
            if entity.get(key, UNDEFINED) is UNDEFINED:
                entity[key] = default
        return entity

    async def find_recent(self, tenant_id: str) -> list[dict[str, Any]]:
        self.calls.append(["find", {"where": {"tenantId": tenant_id}, "order": {"createdAt": "DESC"}, "take": 100}])
        return self.find_rows

    async def query(self, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
        self.calls.append(["query", sql, parameters])
        return self.count_rows.pop(0)


class _Settings:
    def __init__(self, min_relevance: float) -> None:
        self.knowledge_min_relevance_score = min_relevance


def _service(scenario: dict[str, Any], calls: list[Any], store: FakeStore) -> RagEvaluationService:
    results = list(scenario.get("results", []))

    async def retrieve(query: str, **options: Any) -> dict[str, Any]:
        calls.append(["retrieve", query, {_OPTION_NAMES.get(k, k): v for k, v in options.items()}])
        return results.pop(0)

    ragas_spec = scenario.get("ragas")

    async def ragas(query: str, response: str, chunks: list[Any]) -> dict[str, Any]:
        calls.append(["ragas", query, response, chunks])
        if ragas_spec == "throw":
            raise RuntimeError("x")
        return dict(ragas_spec)

    async def always_safe(text: str, correlation_id: str, language: str) -> dict[str, Any]:
        return {"status": "SAFE"}

    safety = scenario.get("safety")
    kwargs: dict[str, Any] = {"store": store, "retrieve": retrieve, "ragas_gate": None if ragas_spec is None else ragas}
    if safety is None:
        kwargs["safety_gate"] = None
    elif safety == "safe":
        kwargs["safety_gate"] = always_safe
    return RagEvaluationService(None, **kwargs)  # safety == "real": the ported DevelopmentSafetyGate


async def _run(fn: Any) -> dict[str, Any]:
    try:
        return {"ok": json.loads(js_stringify(await fn()))}
    except TypeError:
        return {"error": "TypeError"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["kind"])
async def test_evaluation_matches_old_backend(case: dict[str, Any]) -> None:
    kind = case["kind"]
    calls: list[Any] = []
    if kind == "run":
        sc = case["scenario"]
        svc = _service(sc, calls, FakeStore(calls, [], []))
        min_relevance = sc["minRelevance"]
        fn: Any = lambda: svc.run_controlled("00000000-0000-0000-0000-000000000000")  # noqa: E731
    elif kind == "record":
        svc = _service({}, calls, FakeStore(calls, [], []))
        min_relevance = 0.35
        args = {_RECORD_ARGS[k]: v for k, v in case["input"].items()}
        fn = lambda: svc.record_retrieval(**args)  # noqa: E731
    elif kind == "dashboard":
        svc = _service({}, calls, FakeStore(calls, case["rows"], []))
        min_relevance = case["minRelevance"]
        tenant = f"tenant-{CASES.index(case) - CASES.index(next(c for c in CASES if c['kind'] == 'dashboard'))}"
        fn = lambda: svc.dashboard(tenant)  # noqa: E731
    else:
        assert kind == "summary"
        svc = _service({}, calls, FakeStore(calls, [], case["countRows"]))
        min_relevance = 0.35
        tenant = f"tenant-{CASES.index(case) - CASES.index(next(c for c in CASES if c['kind'] == 'summary'))}"
        fn = lambda: svc.admin_summary(tenant)  # noqa: E731
    with mock.patch.object(evaluation, "get_settings", lambda: _Settings(min_relevance)):
        result = await _run(fn)
    assert result == case["expected"]["result"]
    assert json.loads(js_stringify(calls)) == case["expected"]["calls"]


def test_controlled_cases_are_the_old_ones() -> None:
    assert len(RagEvaluationService.controlled_cases) == 25
    assert sum(1 for c in RagEvaluationService.controlled_cases if c["isEscalation"]) == 5
