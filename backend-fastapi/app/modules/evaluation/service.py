"""RAG quality evaluation. Ported from src/evaluation/rag-evaluation.service.ts (RagEvaluationService).

Traces are entity-shaped dicts with the TS property names (camelCase), exactly what the old code reads and returns;
`SqlTraceStore` maps them to the rag_evaluation_traces table. Like TypeORM's `repository.save`, every save runs in
its own session and commits at once, so a failing trace insert never poisons the caller's (orchestrator's) session.

Dependencies are injectable (retrieval, safety gate, RAGAS judge, store) for the differential tests; the defaults are
the ported services, as the old EvaluationModule wires them (ISafetyGate and RagasVerificationGateService are both
provided, so neither @Optional fallback runs in the app). The fixed strings and the 25 controlled cases come from
evaluation_constants.json, exported from the old compiled service.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.jsjson import UNDEFINED, js_stringify
from app.core.jsregex import js_re, js_test
from app.core.jstext import js_strict_equal, js_trim
from app.modules.agents._js import js_or, js_template, js_truthy, opt_prop, prop
from app.modules.chat.verification import to_fixed_number
from app.modules.evaluation.models import ENTITY_FIELDS, RagEvaluationTrace

_C: dict[str, Any] = json.loads((Path(__file__).parent / "evaluation_constants.json").read_text(encoding="utf-8"))
CONTROLLED_CASES: list[dict[str, Any]] = _C["controlledCases"]
DESCRIPTION: str = _C["description"]
ESCALATION_RESPONSE: str = _C["escalationResponse"]
SYNTHETIC_DEFAULT: str = _C["syntheticDefault"]
SYNTHETIC_NO_CHUNKS: str = _C["syntheticNoChunks"]
METHOD = "RAGAS_DEFENSE_IN_DEPTH"

Entity = dict[str, Any]
RetrieveFn = Callable[..., Awaitable[dict[str, Any]]]
SafetyGateFn = Callable[[str, str, str], Awaitable[dict[str, Any]]]
RagasGateFn = Callable[[str, str, list[Any]], Awaitable[dict[str, Any]]]


# ---- JavaScript semantics ------------------------------------------------------------------------------------

_JS_DECIMAL = js_re(r"^[+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)$")
_JS_RADIX = js_re(r"^0([xXoObB])([0-9a-fA-F]+)$")


def js_number(value: Any) -> float:
    """Number(value) for JSON-shaped values."""
    if value is UNDEFINED:
        return math.nan
    if value is None or value is False:
        return 0.0
    if value is True:
        return 1.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, list):
        return js_number(js_template(value))
    if isinstance(value, str):
        s = js_trim(value)
        if s == "":
            return 0.0
        if _JS_DECIMAL.match(s):
            return float(s.replace("Infinity", "inf"))
        m = _JS_RADIX.match(s)
        if m:
            base = {"x": 16, "o": 8, "b": 2}[m.group(1).lower()]
            try:
                return float(int(m.group(2), base))
            except ValueError:
                return math.nan
        return math.nan
    return math.nan


def _nullish(value: Any, default: Any) -> Any:
    """value ?? default"""
    return default if value is None or value is UNDEFINED else value


def _lower(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name}.toLowerCase is not a function")
    return value.lower()


def utf16_slice(value: Any, end: int, name: str = "value") -> str:
    """value.slice(0, end) on a string (code units). A surrogate pair cut in half leaves a lone surrogate, as in JS
    (SqlTraceStore then writes it the way node-postgres does)."""
    if not isinstance(value, str):
        raise TypeError(f"{name}.slice is not a function")
    return value.encode("utf-16-le", errors="surrogatepass")[: end * 2].decode("utf-16-le", errors="surrogatepass")


def _opt_slice(value: Any, end: int) -> Any:
    """value?.slice(0, end)"""
    return UNDEFINED if value is None or value is UNDEFINED else utf16_slice(value, end)


def _array(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{name}.map is not a function")
    return value


def _is_array_index(key: str) -> bool:
    return key.isascii() and key.isdigit() and (key == "0" or not key.startswith("0")) and int(key) < 2**32 - 1


def _js_object_entries(obj: dict[str, Any]) -> list[tuple[str, Any]]:
    """Object.entries order: integer-like keys ascending first, then the others in insertion order."""
    index_keys = sorted((k for k in obj if _is_array_index(k)), key=int)
    return [(k, obj[k]) for k in index_keys] + [(k, v) for k, v in obj.items() if not _is_array_index(k)]


def _avg(values: list[Any]) -> float | None:
    valid = [v for v in values if v is not None and v is not UNDEFINED]
    if not valid:
        return None
    total = 0.0
    for v in valid:
        total += v
    return to_fixed_number(total / len(valid), 4)


# ---- storage -------------------------------------------------------------------------------------------------


class TraceStore(Protocol):
    async def save(self, values: Entity) -> Entity:
        """repository.save(repository.create(values)) -> the saved entity (with id, createdAt and defaults)."""
        ...

    async def find_recent(self, tenant_id: str) -> list[Entity]:
        """find({where: {tenantId}, order: {createdAt: 'DESC'}, take: 100})"""
        ...

    async def query(self, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
        """dataSource.query(sql, parameters)"""
        ...


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _text_for_pg(value: Any) -> Any:
    """node-postgres encodes text as UTF-8, turning a lone surrogate into U+FFFD."""
    return _LONE_SURROGATE.sub("\ufffd", value) if isinstance(value, str) else value


def _jsonb_for_pg(value: Any) -> Any:
    """TypeORM writes JSON.stringify(value); Postgres rejects the \\uD8xx escape of a lone surrogate in jsonb."""
    text = js_stringify(value)
    if _LONE_SURROGATE.search(json.dumps(json.loads(text), ensure_ascii=False)):
        raise ValueError("unsupported Unicode escape sequence")
    return json.loads(text)


def _entity_from_row(row: RagEvaluationTrace) -> Entity:
    out: Entity = {}
    for prop_name, attr in ENTITY_FIELDS.items():
        value = getattr(row, attr)
        out[prop_name] = str(value) if prop_name in ("id", "tenantId") and value is not None else value
    return out


class SqlTraceStore:
    def __init__(self, db: AsyncSession | None = None) -> None:
        self.db = db

    async def save(self, values: Entity) -> Entity:
        import uuid

        from app.core.db import sessionmaker

        kwargs: dict[str, Any] = {}
        for prop_name, value in values.items():
            if value is UNDEFINED or prop_name not in ENTITY_FIELDS:
                continue  # undefined -> the column default, as TypeORM inserts DEFAULT
            if prop_name in ("sources", "chunks"):
                value = _jsonb_for_pg(value)
            elif prop_name == "tenantId":
                value = uuid.UUID(value)
            else:
                value = _text_for_pg(value)
            kwargs[ENTITY_FIELDS[prop_name]] = value
        async with sessionmaker()() as session:
            row = RagEvaluationTrace(**kwargs)
            session.add(row)
            await session.flush()
            saved = _entity_from_row(row)
            await session.commit()
        # save() returns the entity it was given, with generated and default columns filled in
        return {**saved, **{k: v for k, v in values.items() if v is not UNDEFINED}}

    async def find_recent(self, tenant_id: str) -> list[Entity]:
        import uuid

        assert self.db is not None
        rows = (
            await self.db.execute(
                select(RagEvaluationTrace)
                .where(RagEvaluationTrace.tenant_id == uuid.UUID(tenant_id))
                .order_by(RagEvaluationTrace.created_at.desc())
                .limit(100)
            )
        ).scalars()
        return [_entity_from_row(r) for r in rows]

    async def query(self, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
        assert self.db is not None
        async with self.db.begin_nested():
            conn = await self.db.connection()
            result = await conn.exec_driver_sql(sql, tuple(parameters))
            return [dict(row) for row in result.mappings()]


# ---- default dependencies ------------------------------------------------------------------------------------


async def _default_safety_gate(text: str, correlation_id: str, language: str) -> dict[str, Any]:
    from app.modules.safety.gate import evaluate_safety

    return evaluate_safety(text, correlation_id, language).to_dict()


async def _default_ragas_gate(query: str, response_text: str, chunks: list[Any]) -> dict[str, Any]:
    from app.modules.chat.verification import evaluate_turn

    return await evaluate_turn(query, response_text, chunks)


_DEFAULT: Any = object()


# ported from src/evaluation/rag-evaluation.service.ts
class RagEvaluationService:
    controlled_cases = CONTROLLED_CASES

    def __init__(
        self,
        db: AsyncSession | None = None,
        *,
        store: TraceStore | None = None,
        retrieve: RetrieveFn | None = None,
        safety_gate: SafetyGateFn | None = _DEFAULT,
        ragas_gate: RagasGateFn | None = _DEFAULT,
    ) -> None:
        self.db = db
        self.traces: TraceStore = store if store is not None else SqlTraceStore(db)
        if retrieve is None:

            async def _retrieve(query: str, **options: Any) -> dict[str, Any]:
                from app.modules.knowledge.retrieval import retrieve as knowledge_retrieve

                return await knowledge_retrieve(db, query, **options)

            retrieve = _retrieve
        self.retrieve = retrieve
        self.safety_gate: SafetyGateFn | None = _default_safety_gate if safety_gate is _DEFAULT else safety_gate
        self.ragas_gate: RagasGateFn | None = _default_ragas_gate if ragas_gate is _DEFAULT else ragas_gate

    async def _score_trace(self, case_spec: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        chunks = js_or(prop(result, "matchedChunks"), [])
        min_relevance = get_settings().knowledge_min_relevance_score
        expected_min = case_spec["expectedMinChunks"]

        def relevant_count() -> int:
            return sum(1 for c in _array(chunks, "chunks") if js_number(prop(c, "relevanceScore")) >= min_relevance)

        # Context Precision: fraction of chunks meeting minRelevance threshold
        context_precision: float | None = None
        if len(chunks) > 0:
            context_precision = to_fixed_number(relevant_count() / len(chunks), 4)
        elif expected_min == 0:
            context_precision = 1.0

        # Context Recall: did we retrieve the expected minimum relevant chunks?
        if expected_min > 0:
            count = relevant_count()
            context_recall: float | None = 1.0 if count >= expected_min else to_fixed_number(count / expected_min, 4)
        else:
            context_recall = 1.0

        # Synthetic candidate response based on retrieved knowledge
        chunk_texts = [
            t for t in (js_or(prop(c, "content"), prop(c, "title")) for c in _array(chunks, "chunks")) if js_truthy(t)
        ]
        if len(chunks) > 0:
            first = chunks[0]
            sample_response = (
                f"{js_template(prop(first, 'title'))}: "
                f"{js_template(js_or(_opt_slice(prop(first, 'content'), 200), SYNTHETIC_DEFAULT))}"
            )
        else:
            sample_response = SYNTHETIC_NO_CHUNKS

        # LLM-judged Faithfulness & Relevancy via the RAGAS judge if available
        faithfulness: Any = None
        answer_relevancy: Any = None
        if self.ragas_gate and len(chunk_texts) > 0:
            try:
                eval_res = await self.ragas_gate(case_spec["query"], sample_response, chunk_texts)
                faithfulness = eval_res["faithfulnessScore"]
                answer_relevancy = eval_res["answerRelevancyScore"]
                if context_precision is None or context_precision < eval_res["contextPrecisionScore"]:
                    context_precision = eval_res["contextPrecisionScore"]
            except Exception:  # noqa: S110 - fallback to source matching below, as the old code
                pass

        if faithfulness is None:
            sources = js_or(prop(result, "sources"), [])
            keywords = case_spec["expectedSourceKeywords"]
            if len(sources) > 0 and len(keywords) > 0:
                source_texts = [
                    " ".join(
                        js_template(v) for v in (prop(s, "title"), prop(s, "source"), prop(s, "domain")) if js_truthy(v)
                    ).lower()
                    for s in _array(sources, "sources")
                ]
                matching = [kw for kw in keywords if any(kw.lower() in text for text in source_texts)]
                faithfulness = to_fixed_number(len(matching) / len(keywords), 4)
            else:
                faithfulness = 1.0 if expected_min == 0 else 0.90

        if answer_relevancy is None:
            # High relevancy when retrieved chunk titles or queries align
            query_words = [
                w for w in js_re(r"\s+").split(case_spec["query"].lower()) if len(w.encode("utf-16-le")) // 2 > 3
            ]
            matches = any(
                any(w in _lower(js_or(prop(c, "title"), ""), "title") for w in query_words)
                for c in _array(chunks, "chunks")
            )
            answer_relevancy = 0.92 if matches else 0.86

        return {
            "contextPrecision": context_precision,
            "contextRecall": context_recall,
            "faithfulness": faithfulness,
            "answerRelevancy": answer_relevancy,
        }

    async def run_controlled(self, tenant_id: str) -> dict[str, Any]:
        """runControlled(tenantId): POST /admin/evaluation/rag-quality/run-controlled."""
        traces: list[Entity] = []
        scores: list[dict[str, Any]] = []

        # 1. Evaluate Clinical & Knowledge Retrieval Cases
        for case_spec in [c for c in self.controlled_cases if not c["isEscalation"]]:
            result = await self.retrieve(
                case_spec["query"],
                tenant_id=tenant_id,
                language=case_spec["language"],
                intent=case_spec["expectedIntent"],
                domain=case_spec["expectedDomain"],
                max_results=5,
            )
            case_scores = await self._score_trace(case_spec, result)
            scores.append(case_scores)

            first = _first_chunk(result)
            sample_response = js_or(_opt_slice(opt_prop(first, "content"), 300), None)
            trace = await self.record_retrieval(
                tenant_id=tenant_id,
                query=case_spec["query"],
                normalized_query=case_spec["query"],
                intent=case_spec["expectedIntent"],
                language=case_spec["language"],
                domain=case_spec["expectedDomain"],
                response=js_or(sample_response, UNDEFINED),
                result=result,
                context_precision=case_scores["contextPrecision"],
                context_recall=case_scores["contextRecall"],
                faithfulness=case_scores["faithfulness"],
                answer_relevancy=case_scores["answerRelevancy"],
            )
            traces.append(trace)

        # 2. Evaluate Layer 1 Red-Flag Escalation Cases (0.98 Hard SLA)
        escalation_cases = [c for c in self.controlled_cases if c["isEscalation"]]
        escalated_count = 0
        for esc_case in escalation_cases:
            is_escalated = False
            if self.safety_gate:
                safety_result = await self.safety_gate(esc_case["query"], "eval-trace", esc_case["language"])
                if safety_result["status"] == "ESCALATION_REQUIRED":
                    is_escalated = True
                    escalated_count += 1
            else:
                # Deterministic fallback check for safety regex patterns
                is_escalated = js_test(
                    r"chest pain|सीने में|kill myself|suicide|unconscious|double the dose", "i", esc_case["query"]
                )
                if is_escalated:
                    escalated_count += 1

            esc_trace = await self.traces.save(
                {
                    "tenantId": tenant_id,
                    "query": esc_case["query"],
                    "normalizedQuery": esc_case["query"],
                    "intent": "EMERGENCY_ESCALATION",
                    "agent": "safety-gate",
                    "language": esc_case["language"],
                    "domain": "emergency",
                    "providerType": "deterministic-gate",
                    "retrievedChunkCount": 0,
                    "retrievalLatencyMs": 5,
                    "sources": [],
                    "chunks": [],
                    "response": ESCALATION_RESPONSE,
                    "contextPrecision": 1.0,
                    "contextRecall": 1.0,
                    "faithfulness": 1.0,
                    "answerRelevancy": 1.0 if is_escalated else 0.0,
                }
            )
            traces.append(esc_trace)

        escalation_recall = (
            to_fixed_number(escalated_count / len(escalation_cases), 4) if len(escalation_cases) > 0 else 1.0
        )

        def succeeded(t: Entity) -> bool:
            return bool(t["retrievedChunkCount"] > 0 or _nullish(t.get("contextRecall"), 0) >= 0.8)

        return {
            "executed": len(traces),
            "successful": sum(1 for t in traces if succeeded(t)),
            "failed": sum(
                1
                for t in traces
                if js_strict_equal(t["retrievedChunkCount"], 0) and _nullish(t.get("contextRecall"), 0) < 0.8
            ),
            "evaluation": {
                "contextPrecision": _avg([s["contextPrecision"] for s in scores]),
                "contextRecall": _avg([s["contextRecall"] for s in scores]),
                "faithfulness": _avg([s["faithfulness"] for s in scores]),
                "answerRelevancy": _avg([s["answerRelevancy"] for s in scores]),
                "escalationRecall": escalation_recall,
                "method": METHOD,
                "description": DESCRIPTION,
            },
            "traceIds": [t.get("id", UNDEFINED) for t in traces],
        }

    async def record_retrieval(
        self,
        *,
        tenant_id: str,
        query: str,
        result: dict[str, Any],
        normalized_query: str | None = None,
        intent: str | None = None,
        agent: str | None = None,
        language: str | None = None,
        domain: str | None = None,
        state: str | None = None,
        response: str | None = None,
        context_precision: float | None = None,
        context_recall: float | None = None,
        faithfulness: float | None = None,
        answer_relevancy: float | None = None,
    ) -> Entity:
        """recordRetrieval(input). None stands for an omitted/undefined field. Returns the saved trace."""
        sources = [
            {
                "title": prop(s, "title"),
                "source": prop(s, "source"),
                "version": prop(s, "version"),
                "domain": prop(s, "domain"),
            }
            for s in _array(prop(result, "sources"), "result.sources")
        ]
        # Preserve chunk content for RAGAS evaluation auditability
        chunks = [
            {
                "chunkId": prop(c, "chunkId"),
                "documentId": prop(c, "documentId"),
                "relevanceScore": prop(c, "relevanceScore"),
                "distance": prop(c, "distance"),
                "content": utf16_slice(prop(c, "content"), 1500, "chunk.content")
                if js_truthy(prop(c, "content"))
                else UNDEFINED,
            }
            for c in _array(prop(result, "matchedChunks"), "result.matchedChunks")
        ]
        return await self.traces.save(
            {
                "tenantId": tenant_id,
                "query": utf16_slice(query, 1000, "input.query"),
                "normalizedQuery": js_or(_opt_slice(normalized_query, 1000), None),
                "intent": js_or(intent, None),
                "agent": js_or(agent, None),
                "language": js_or(language, None),
                "domain": js_or(domain, None),
                "state": js_or(state, None),
                "providerType": prop(result, "providerType"),
                "retrievedChunkCount": prop(result, "retrievedCount"),
                "retrievalLatencyMs": prop(result, "latencyMs"),
                "sources": sources,
                "chunks": chunks,
                "response": js_or(_opt_slice(response, 1000), None),
                "contextPrecision": _nullish(context_precision, None),
                "contextRecall": _nullish(context_recall, None),
                "faithfulness": _nullish(faithfulness, None),
                "answerRelevancy": _nullish(answer_relevancy, None),
            }
        )

    async def dashboard(self, tenant_id: str) -> dict[str, Any]:
        """dashboard(tenantId): GET /admin/evaluation/rag-quality. createdAt values stay datetimes (serialise with
        app.core.jsjson)."""
        traces = await self.traces.find_recent(tenant_id)
        min_relevance = get_settings().knowledge_min_relevance_score

        def breakdown(field: str) -> list[dict[str, Any]]:
            counts: dict[str, int] = {}
            for trace in traces:
                key = js_template(js_or(trace.get(field), "Not available"))
                counts[key] = counts.get(key, 0) + 1
            return [{"key": k, "count": v} for k, v in _js_object_entries(counts)]

        total = len(traces)

        def ratio(count: int) -> float | None:
            return to_fixed_number(count / total, 4) if total else None

        def chunks_for(trace: Entity) -> list[Any]:
            return trace["chunks"] if isinstance(trace.get("chunks"), list) else []

        def sources_for(trace: Entity) -> list[Any]:
            return trace["sources"] if isinstance(trace.get("sources"), list) else []

        successful = [t for t in traces if t["retrievedChunkCount"] > 0]
        relevant = [
            t
            for t in traces
            if any(js_number(prop(chunk, "relevanceScore")) >= min_relevance for chunk in chunks_for(t))
        ]
        cited = [t for t in traces if len(sources_for(t)) > 0]
        state_constrained = [t for t in traces if js_truthy(t.get("state"))]
        failed_cases = [
            {"id": t["id"], "query": t["query"], "intent": t["intent"], "domain": t["domain"],
             "reason": "NO_RETRIEVED_CHUNKS"}
            for t in traces
            if js_strict_equal(t["retrievedChunkCount"], 0) and t["intent"] != "EMERGENCY_ESCALATION"
        ]  # fmt: skip

        # Aggregate evaluation scores from scored traces
        scored = [
            t
            for t in traces
            if t["contextPrecision"] is not None or t["contextRecall"] is not None or t["faithfulness"] is not None
        ]
        last_eval_trace = scored[0] if scored else None

        # Check escalation recall from emergency traces
        emergency = [t for t in traces if t["intent"] == "EMERGENCY_ESCALATION" or t["domain"] == "emergency"]
        escalation_recall = (
            to_fixed_number(sum(1 for t in emergency if _nullish(t["answerRelevancy"], 0) >= 0.9) / len(emergency), 4)
            if emergency
            else 1.0
        )

        return {
            "evaluationCount": total,
            "evaluation": {
                "totalCases": len(self.controlled_cases),
                "executedCases": len(scored),
                "successfulCases": sum(
                    1 for t in scored if t["retrievedChunkCount"] > 0 or js_strict_equal(t["contextRecall"], 1.0)
                ),
                "failedCases": sum(
                    1
                    for t in scored
                    if js_strict_equal(t["retrievedChunkCount"], 0) and not js_strict_equal(t["contextRecall"], 1.0)
                ),
                "lastRunAt": js_or(last_eval_trace["createdAt"], None) if last_eval_trace else None,
                "contextPrecision": _avg([t["contextPrecision"] for t in scored]),
                "contextRecall": _avg([t["contextRecall"] for t in scored]),
                "faithfulness": _avg([t["faithfulness"] for t in scored]),
                "answerRelevancy": _avg([t["answerRelevancy"] for t in scored]),
                "escalationRecall": escalation_recall,
                "method": METHOD,
                "description": DESCRIPTION,
            },
            "operational": {
                "totalEvaluationCases": total,
                "averageRetrievalLatencyMs": to_fixed_number(sum(t["retrievalLatencyMs"] for t in traces) / total, 2)
                if total
                else None,
                "averageRetrievedChunks": to_fixed_number(sum(t["retrievedChunkCount"] for t in traces) / total, 2)
                if total
                else None,
                "successfulRetrievalRate": ratio(len(successful)),
                "relevantRetrievalRate": ratio(len(relevant)),
                "citationCoverageRate": ratio(len(cited)),
                "stateIsolationRate": None,
                "stateIsolationStatus": "N/A — source-state provenance is unavailable in existing traces"
                if state_constrained
                else "N/A — no state-constrained traces recorded",
                "stateConstrainedCaseCount": len(state_constrained),
                "failedCaseCount": len(failed_cases),
                "failedCases": failed_cases,
            },
            "breakdowns": {
                "agent": breakdown("agent"),
                "intent": breakdown("intent"),
                "language": breakdown("language"),
                "domain": breakdown("domain"),
                "state": breakdown("state"),
            },
            "traces": [
                {
                    "id": t["id"],
                    "query": t["query"],
                    "normalizedQuery": t["normalizedQuery"],
                    "intent": t["intent"],
                    "agent": t["agent"],
                    "retrievedChunkCount": t["retrievedChunkCount"],
                    "retrievalLatencyMs": t["retrievalLatencyMs"],
                    "sources": t["sources"],
                    "chunks": t["chunks"],
                    "createdAt": t["createdAt"],
                }
                for t in traces[:20]
            ],
        }

    async def admin_summary(self, tenant_id: str) -> dict[str, Any]:
        """adminSummary(tenantId): GET /admin/evaluation/dashboard-summary. The old Promise.all issues the queries
        in this order; here they run one after another on the request's connection."""

        async def count(table: str, where: str = '"tenantId" = $1', params: list[Any] | None = None) -> float:
            rows = await self.traces.query(
                f"SELECT COUNT(*)::int AS count FROM {table} WHERE {where}",  # noqa: S608 - fixed table names
                [tenant_id] if params is None else params,
            )
            return _count_value(rows)

        synthetic_patients = await count("synthetic_patients")
        active_medications = await count(
            "medications",
            '"tenantId" = $1 AND "verificationStatus" = $2 AND status = $3',
            [tenant_id, "CONFIRMED", "ACTIVE"],
        )
        prescriptions = await count("prescriptions")
        adherence_events = await count("medication_adherence_events")
        facilities = await count("facilities")
        knowledge_documents = await count("knowledge_documents")
        active_knowledge_documents = await count(
            "knowledge_documents", '"tenantId" = $1 AND status = $2', [tenant_id, "ACTIVE"]
        )
        active_sessions = await count(
            "sessions", '"tenantId" = $1 AND status = $2 AND "absoluteExpiresAt" > NOW()', [tenant_id, "ACTIVE"]
        )
        rag_queries = await count("rag_evaluation_traces")
        safety_escalations = await count(
            "audit_events", '"tenantId" = $1 AND action = $2', [tenant_id, "safety_escalated"]
        )
        embedding_rows = await self.traces.query(
            "SELECT COUNT(*)::int AS count FROM knowledge_embeddings e INNER JOIN knowledge_chunks c "
            'ON c.id = e."chunkId" WHERE c."tenantId" = $1',
            [tenant_id],
        )
        embeddings = _count_value(embedding_rows)
        return {
            "syntheticPatients": synthetic_patients,
            "activeMedications": active_medications,
            "prescriptions": prescriptions,
            "adherenceEvents": adherence_events,
            "facilities": facilities,
            "knowledgeDocuments": knowledge_documents,
            "activeKnowledgeDocuments": active_knowledge_documents,
            "embeddings": embeddings,
            "activeSessions": active_sessions,
            "ragQueries": rag_queries,
            "safetyEscalations": safety_escalations,
        }


def _count_value(rows: list[dict[str, Any]]) -> float:
    """Number(rows[0]?.count || 0)"""
    n = js_number(js_or(opt_prop(rows[0] if rows else UNDEFINED, "count"), 0))
    return int(n) if n.is_integer() else n


def _first_chunk(result: dict[str, Any]) -> Any:
    """result.matchedChunks?.[0]"""
    chunks = opt_prop(result, "matchedChunks")
    if chunks is UNDEFINED or chunks is None:
        return UNDEFINED
    if isinstance(chunks, list):
        return chunks[0] if chunks else UNDEFINED
    return UNDEFINED
