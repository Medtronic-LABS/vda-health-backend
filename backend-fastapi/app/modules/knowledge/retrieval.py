"""Semantic knowledge retrieval over pgvector. Ported from src/knowledge/services/knowledge-retrieval.service.ts.

The result dicts are the old KnowledgeRetrievalResult / KnowledgeMatchChunk objects (src/knowledge/models/
knowledge-retrieval.model.ts), JSON-ready, with the old key order.

The SQL is the old raw query text with the same positional ($n) parameters, run through exec_driver_sql (the asyncpg
dialect uses the numeric_dollar paramstyle). node-postgres sends every parameter as text and lets the server infer
the type; asyncpg encodes from the server-inferred type, so values are converted the way the server would read
node-postgres' text (see `_pg_number`).
"""

from __future__ import annotations

import contextlib
import logging
import math
import re
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.jsjson import _js_number
from app.core.jstext import js_trim
from app.integrations.embeddings import local_embeddings
from app.modules.knowledge import dev_knowledge
from app.modules.knowledge.dev_knowledge import format_knowledge_prompt, source_citations
from app.modules.knowledge.terminology import js_regex

logger = logging.getLogger("KnowledgeRetrievalService")

_ASCII_TOKEN = re.compile(r"[a-z0-9]+")
_GENERIC_SERVICE_WORDS = {"test", "scan", "blood", "service", "diagnostic", "imaging"}
_SERVICE_TABLE_TERM = js_regex(r"^(?:x[\s-]*ray|radiography|mri|magnetic resonance imaging)$", "i")


# ---- JavaScript number helpers -------------------------------------------------------------------------------------


def utf16_len(text: str) -> int:
    """String.prototype.length (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def js_to_fixed_number(x: float, digits: int = 4) -> float:
    """Number(x.toFixed(digits)). toFixed rounds the exact binary value half away from zero."""
    if math.isnan(x) or math.isinf(x) or abs(x) >= 1e21:
        return x
    return float(Decimal(x).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def js_max(*values: float) -> float:
    """Math.max: NaN if any argument is NaN."""
    return math.nan if any(math.isnan(v) for v in values) else max(values)


def js_min(*values: float) -> float:
    """Math.min: NaN if any argument is NaN."""
    return math.nan if any(math.isnan(v) for v in values) else min(values)


def _js_or_zero(value: Any) -> float:
    """Number(value || 0): null, 0 and NaN all become 0."""
    if value is None:
        return 0.0
    n = float(value)
    return 0.0 if (n == 0 or math.isnan(n)) else n


def _pg_number(value: float) -> int | float:
    """A JS number bound to an integer placeholder: node-postgres sends String(n). An integral value parses as a
    bigint; anything else ('NaN', '2.5', '2e+21') is rejected by PostgreSQL, so it is passed through as a float,
    which asyncpg rejects for an integer placeholder in the same way (the caller catches either error)."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return int(value)
    return value


def vector_literal(embedding: list[float]) -> str:
    """`[${vector.join(',')}]`"""
    return "[" + ",".join(_js_number(v) for v in embedding) + "]"


# ---- IPHS lexical supplement ---------------------------------------------------------------------------------------


# ported from src/knowledge/services/knowledge-retrieval.service.ts (iphsServiceTermPattern)
def iphs_service_term_pattern(term: str) -> str | None:
    """Exact service evidence only; broad words cannot become capability matches. Returns a PostgreSQL regex."""
    tokens = _ASCII_TOKEN.findall(js_trim(term).lower())
    if (
        utf16_len(term) > 80
        or not tokens
        or len(tokens) > 6
        or all(t in _GENERIC_SERVICE_WORDS for t in tokens)
        or (len(tokens) == 1 and len(tokens[0]) < 3)
    ):
        return None
    return "(^|[^a-z0-9])" + "[^a-z0-9]+".join(tokens) + "($|[^a-z0-9])"


async def _query(db: AsyncSession, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
    """dataSource.query(sql, parameters): positional $n parameters, rows as dicts.

    dataSource.query runs on a pooled connection outside any caller transaction, so a failing statement cannot
    poison the caller's work. A savepoint gives the caller's session the same isolation from a failed query."""
    async with db.begin_nested():
        conn = await db.connection()
        result = await conn.exec_driver_sql(sql, tuple(parameters))
        return [dict(row) for row in result.mappings()]


def _str(value: Any) -> Any:
    """uuid columns come back from asyncpg as UUID objects; node-postgres returns strings."""
    return None if value is None else str(value)


async def health_check(db: AsyncSession | None) -> bool:
    if not get_settings().knowledge_rag_enabled:
        return await dev_knowledge.health_check()
    try:
        if db is not None:
            await _query(db, "SELECT 1;", [])
            return True
    except Exception:
        return False
    return True


# ported from src/knowledge/services/knowledge-retrieval.service.ts (retrieveIphsServiceChunks)
async def retrieve_iphs_service_chunks(
    db: AsyncSession | None,
    terms: list[str],
    tenant_id: str | None,
    state: str | None = None,
    max_results: float = 3,
) -> list[dict[str, Any]]:
    """Bounded lexical supplement for the active, tenant-owned IPHS corpus."""
    if not tenant_id:
        return []
    if not get_settings().knowledge_rag_enabled or db is None:
        raise RuntimeError("IPHS_INDEX_UNAVAILABLE")
    patterns: list[str] = []
    for term in terms:
        pattern = iphs_service_term_pattern(term)
        if pattern and pattern not in patterns:
            patterns.append(pattern)
    if not patterns:
        return []
    rank_service_table = any(_SERVICE_TABLE_TERM.search(js_trim(t)) for t in terms)
    order_by = (
        """CASE WHEN c.content ~* 'Diagnostic Services' THEN 0 ELSE 1 END, "cosineDistance" ASC"""
        if rank_service_table
        else '"cosineDistance" ASC'
    )

    try:
        embedding = await local_embeddings.generate_embedding(" ".join(terms))
        parameters: list[Any] = [tenant_id, patterns, vector_literal(embedding)]
        state_filter = ""
        if state:
            parameters.append(state)
            state_filter = f"AND (c.state = ${len(parameters)} OR c.state IS NULL)"
        parameters.append(_pg_number(js_min(js_max(float(max_results), 1), 6)))
        rows = await _query(
            db,
            f"""SELECT c.id AS "chunkId", c."documentId", c."documentVersion",
                d.title, c.content, c.source, c.language, c.domain,
                c.category, c.metadata,
                (e.embedding <=> $3::vector) AS "cosineDistance"
         FROM knowledge_embeddings e
         JOIN knowledge_chunks c ON e."chunkId" = c.id
         JOIN knowledge_documents d ON c."documentId" = d.id
         WHERE d.status = 'ACTIVE'
           AND d."tenantId" = $1 AND c."tenantId" = $1
           AND d.domain = 'healthcare_facilities'
           AND c.domain = 'healthcare_facilities'
           AND d.category = 'iphs_2022_facility_standards'
           AND c.category = 'iphs_2022_facility_standards'
           AND d.title ILIKE 'IPHS 2022%'
           AND d.source ILIKE '%Indian Public Health Standards%'
           AND c.content ~* ANY($2::text[])
           {state_filter}
         ORDER BY {order_by}
         LIMIT ${len(parameters)}""",  # noqa: S608 - only fixed fragments are interpolated; values are bound
            parameters,
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            raw = row["cosineDistance"]
            distance = 0.0 if raw is None else float(raw)  # Number(null) is 0
            out.append(
                {
                    "chunkId": _str(row["chunkId"]),
                    "documentId": _str(row["documentId"]),
                    "documentVersion": row["documentVersion"],
                    "title": row["title"],
                    "content": row["content"],
                    "source": row["source"],
                    "language": row["language"],
                    "domain": row["domain"],
                    "category": row["category"],
                    "relevanceScore": js_to_fixed_number(js_max(0, js_min(1, 1 - distance))),
                    "distance": js_to_fixed_number(distance),
                    "metadata": row["metadata"],
                }
            )
        return out
    except Exception as error:
        logger.warning("IPHS lexical retrieval unavailable: %s", _error_message(error))
        raise


# ---- semantic retrieval --------------------------------------------------------------------------------------------


def _error_message(error: BaseException) -> str:
    """`err instanceof Error ? err.message : String(err)`; HttpError's str() is its message."""
    return str(error)


def _empty_result(intent: str | None, provider_type: str, start_ms: int) -> dict[str, Any]:
    return {
        "matchedChunks": [],
        "sources": [],
        "formattedKnowledgePrompt": "",
        "retrievedCount": 0,
        "intent": intent or "GENERAL_HEALTH_QUERY",
        "providerType": provider_type,
        "latencyMs": _now_ms() - start_ms,
    }


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _audit(**kwargs: Any) -> None:
    # The old AuditService saves through its own repository, outside the caller's transaction.
    from app.core.db import sessionmaker
    from app.modules.audit.service import log_event

    async with sessionmaker()() as audit_db:
        await log_event(audit_db, **kwargs)


def _record_metrics(intent: str | None, latency_ms: int) -> None:
    from app.modules.observability.metrics import metrics

    with contextlib.suppress(Exception):  # fail-safe, as the old code
        metrics.record_knowledge_request(
            intent_category=intent or "UNKNOWN",
            provider_type="postgres_pgvector",
            status="SUCCESS",
            duration_ms=latency_ms,
        )


# ported from src/knowledge/services/knowledge-retrieval.service.ts (retrieve)
async def retrieve(
    db: AsyncSession | None,
    query: str | None = "",
    *,
    tenant_id: str | None,
    domain: str | None = None,
    language: str | None = None,
    max_results: float | None = 5,
    min_relevance_score: float | None = None,
    document_id: str | None = None,
    intent: str | None = None,
    category: str | None = None,
    role: str | None = None,
    state: str | None = None,
    state_match_mode: str | None = None,
    district: str | None = None,
    max_context_length: float | None = None,
    **other_options: Any,
) -> dict[str, Any]:
    """KnowledgeRetrievalService.retrieve(query, options). Keyword arguments are the KnowledgeRetrievalOptions fields
    in snake_case; None means the option is undefined. `other_options` may carry `options_query` (options.query,
    read only by the development fallback)."""
    start_ms = _now_ms()
    query = "" if query is None else query  # default parameter value for undefined
    settings = get_settings()
    is_rag_enabled = settings.knowledge_rag_enabled

    if not is_rag_enabled:
        logger.info(
            "[RAG] Using DevelopmentKnowledgeService (KNOWLEDGE_RAG_ENABLED=%s)", "true" if is_rag_enabled else "false"
        )
        options: dict[str, Any] = {
            k: v
            for k, v in {
                "tenantId": tenant_id,
                "documentId": document_id,
                "query": other_options.get("options_query"),
                "intent": intent,
                "language": language,
                "domain": domain,
                "category": category,
                "role": role,
                "state": state,
                "stateMatchMode": state_match_mode,
                "district": district,
                "maxResults": max_results,
                "minRelevanceScore": min_relevance_score,
                "maxContextLength": max_context_length,
            }.items()
            if v is not None
        }
        return await dev_knowledge.retrieve(query, options)

    if db is None:
        logger.error("[RAG] PostgreSQL is unavailable while KNOWLEDGE_RAG_ENABLED=true")
        return _empty_result(intent, "postgres_pgvector_unavailable", start_ms)
    if not tenant_id:
        logger.error("[RAG] Authenticated tenant is required for enabled RAG retrieval")
        return _empty_result(intent, "postgres_pgvector_tenant_required", start_ms)

    try:
        await _audit(
            tenant_id=tenant_id,
            subject_abha_ref="anonymous",
            acting_principal="system",
            correlation_id="rag-query-action",
            action="knowledge_retrieval_started",
            entity_name="knowledge_index",
            entity_id="rag-query",
            details={
                "intent": intent or "UNKNOWN",
                "domain": domain or "ALL",
                "language": language or "hi",
            },
        )

        # 1. Dense 384-dim semantic embedding for the query
        query_embedding = await local_embeddings.generate_embedding(query)
        vector_str = vector_literal(query_embedding)

        max_results_value = float(max_results if max_results is not None else settings.knowledge_max_results)
        min_score = float(
            min_relevance_score if min_relevance_score is not None else settings.knowledge_min_relevance_score
        )
        max_context_len = float(
            max_context_length if max_context_length is not None else settings.knowledge_max_context_length
        )

        # 2. pgvector cosine distance search (<=> operator)
        predicates = ["d.status IN ('ACTIVE', 'PUBLISHED')"]
        parameters: list[Any] = [vector_str]
        parameters.append(tenant_id)
        predicates.append(f'c."tenantId" = ${len(parameters)}')
        predicates.append(f'd."tenantId" = ${len(parameters)}')

        def add_filter(column: str, value: str | None, allow_global: bool = False) -> None:
            if not value:
                return
            parameters.append(value)
            position = f"${len(parameters)}"
            predicates.append(
                f"(c.{column} = {position} OR c.{column} IS NULL)" if allow_global else f"c.{column} = {position}"
            )

        add_filter("domain", domain)
        add_filter('"documentId"', document_id)
        add_filter("category", category)
        add_filter("role", role, True)
        add_filter("state", state, state_match_mode != "EXACT")
        add_filter("district", district, True)
        # Language is a preference, not an exclusion: the governed corpus can be English while a patient asks in
        # Hindi; an exact filter would hide all authoritative knowledge.
        language_preference = "0"
        if language:
            parameters.append(language)
            language_preference = f"CASE WHEN c.language = ${len(parameters)} THEN 0 ELSE 1 END"
        parameters.append(_pg_number(max_results_value * 2))

        where = "\n          AND ".join(predicates)
        raw_query = f"""
        SELECT
          c.id AS "chunkId",
          c."documentId",
          c."documentVersion",
          d.title AS "title",
          c.content AS "content",
          c.source AS "source",
          c.language AS "language",
          c.domain AS "domain",
          c.category AS "category",
          c.metadata AS "metadata",
          {language_preference} AS "languagePreference",
          (e.embedding <=> $1::vector) AS "cosineDistance"
        FROM knowledge_embeddings e
        JOIN knowledge_chunks c ON e."chunkId" = c.id
        JOIN knowledge_documents d ON c."documentId" = d.id
        WHERE {where}
        ORDER BY "languagePreference" ASC, "cosineDistance" ASC
        LIMIT ${len(parameters)};
      """  # noqa: S608 - only fixed fragments are interpolated; values are bound

        rows = await _query(db, raw_query, parameters)

        matched_chunks: list[dict[str, Any]] = []
        total_len = 0
        for r in rows:
            # Distance normalisation: cosine distance in [0, 2], score = 1 - distance
            distance = _js_or_zero(r["cosineDistance"])
            score = js_max(0, js_min(1, 1 - distance))
            if score >= min_score:
                content_len = utf16_len(r["content"])
                if total_len + content_len <= max_context_len:
                    matched_chunks.append(
                        {
                            "chunkId": _str(r["chunkId"]),
                            "documentId": _str(r["documentId"]),
                            "documentVersion": r["documentVersion"],
                            "title": r["title"],
                            "content": r["content"],
                            "source": r["source"],
                            "language": r["language"],
                            "domain": r["domain"],
                            "category": r["category"],
                            "relevanceScore": js_to_fixed_number(score),
                            "distance": js_to_fixed_number(distance),
                            "metadata": r["metadata"],
                        }
                    )
                    total_len += content_len
            if len(matched_chunks) >= max_results_value:
                break

        # An enabled RAG environment never substitutes synthetic knowledge for an absent/low-relevance result.
        if not matched_chunks:
            return _empty_result(intent, "postgres_pgvector", start_ms)

        sources = source_citations(matched_chunks)
        formatted_knowledge_prompt = format_knowledge_prompt(matched_chunks)
        latency_ms = _now_ms() - start_ms

        await _audit(
            tenant_id=tenant_id,
            subject_abha_ref="anonymous",
            acting_principal="system",
            correlation_id="rag-query-action",
            action="knowledge_retrieval_completed",
            entity_name="knowledge_index",
            entity_id="rag-query",
            details={
                "intent": intent or "UNKNOWN",
                "chunks_retrieved": len(matched_chunks),
                "latency_ms": latency_ms,
                "provider_type": "postgres_pgvector",
            },
        )
        _record_metrics(intent, latency_ms)

        return {
            "matchedChunks": matched_chunks,
            "sources": sources,
            "formattedKnowledgePrompt": formatted_knowledge_prompt,
            "retrievedCount": len(matched_chunks),
            "intent": intent or "GENERAL_HEALTH_QUERY",
            "providerType": "postgres_pgvector",
            "latencyMs": latency_ms,
        }
    except Exception as error:
        logger.error("[RAG] pgvector retrieval error: %s", _error_message(error))
        return _empty_result(intent, "postgres_pgvector_error", start_ms)
