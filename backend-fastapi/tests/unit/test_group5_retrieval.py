"""Group 5 (knowledge retrieval) unit tests, ported from:

- src/knowledge/services/knowledge-retrieval.service.spec.ts
- src/knowledge/services/knowledge-query-normalizer.service.spec.ts
- src/knowledge/services/terminology-resolver.service.spec.ts
- src/knowledge/providers/local/local-semantic-embedding.provider.spec.ts
plus a few checks of JavaScript semantics the port relies on.
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import pytest

from app.core.errors import HttpError
from app.integrations import embeddings
from app.modules.knowledge import dev_knowledge, retrieval
from app.modules.knowledge.normalizer import (
    GENERAL_HEALTH_QUERY,
    GOVERNMENT_SCHEME_QUERY,
    LAB_RESULT_QUERY,
    MEDICATION_QUERY,
    KnowledgeQueryNormalizerService,
)
from app.modules.knowledge.retrieval import iphs_service_term_pattern
from app.modules.knowledge.terminology import TerminologyResolverService, js_regex
from tests.conftest import make_settings

# ---- knowledge-retrieval.service.spec.ts: bounded IPHS service lexical retrieval -----------------------------------


def test_matches_whole_service_terms_and_excludes_generic_words() -> None:
    mri = js_regex(iphs_service_term_pattern("MRI") or "", "i")
    assert mri.search("Magnetic Resonance Imaging (MRI)")
    assert not mri.search("preMRIvalue")
    assert js_regex(iphs_service_term_pattern("X-ray") or "", "i").search("x-Ray machine")
    for term in ["test", "scan", "blood", "service"]:
        assert iphs_service_term_pattern(term) is None


class _FakeQuery:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, list[Any]]] = []

    async def __call__(self, db: Any, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
        self.calls.append((sql, parameters))
        return self.rows


async def test_retains_exact_iphs_evidence_below_the_vector_threshold_within_active_tenant_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_embedding(text: str) -> list[float]:
        return [0.1, 0.2]

    query = _FakeQuery(
        [
            {
                "chunkId": "mri-chunk",
                "documentId": "iphs-doc",
                "documentVersion": "2022",
                "title": "IPHS 2022 - SDH DH Guidelines",
                "content": "Magnetic Resonance Imaging (MRI) - D D D",
                "source": "Indian Public Health Standards 2022",
                "language": "en",
                "domain": "healthcare_facilities",
                "category": "iphs_2022_facility_standards",
                "metadata": {"chunkIndex": 211},
                "cosineDistance": 0.78,
            }
        ]
    )
    monkeypatch.setattr(embeddings.local_embeddings, "generate_embedding", fake_embedding)
    monkeypatch.setattr(retrieval, "_query", query)

    chunks = await retrieval.retrieve_iphs_service_chunks(object(), ["MRI"], "tenant-one", "Haryana", 3)  # type: ignore[arg-type]
    assert len(chunks) == 1
    assert chunks[0]["relevanceScore"] == 0.22
    sql, parameters = query.calls[0]
    assert "d.status = 'ACTIVE'" in sql
    assert 'd."tenantId" = $1 AND c."tenantId" = $1' in sql
    assert "d.category = 'iphs_2022_facility_standards'" in sql
    assert "c.category = 'iphs_2022_facility_standards'" in sql
    assert "d.title ILIKE 'IPHS 2022%'" in sql
    assert "d.source ILIKE '%Indian Public Health Standards%'" in sql
    assert "c.content ~* ANY($2::text[])" in sql
    assert "ORDER BY CASE WHEN c.content ~* 'Diagnostic Services' THEN 0 ELSE 1 END" in sql
    assert parameters[0] == "tenant-one"
    assert parameters[1] == [iphs_service_term_pattern("MRI")]
    assert "Haryana" in parameters
    assert parameters[2] == "[0.1,0.2]"


async def test_cannot_run_a_lexical_lookup_without_a_tenant_or_a_specific_service_term(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake_embedding(text: str) -> list[float]:
        calls.append(text)
        return []

    query = _FakeQuery([])
    monkeypatch.setattr(embeddings.local_embeddings, "generate_embedding", fake_embedding)
    monkeypatch.setattr(retrieval, "_query", query)
    db: Any = object()
    assert await retrieval.retrieve_iphs_service_chunks(db, ["MRI"], "") == []
    assert await retrieval.retrieve_iphs_service_chunks(db, ["test", "blood"], "tenant-one") == []
    assert query.calls == []
    assert calls == []


# ---- knowledge-query-normalizer.service.spec.ts: shared retrieval query normalization ------------------------------

normalizer = KnowledgeQueryNormalizerService()


def test_uses_one_canonical_scheme_query_for_equivalent_hindi_hinglish_and_english_questions() -> None:
    queries = [
        normalizer.normalize("Ayushman Bharat kya hai?", "hi-Latn", GOVERNMENT_SCHEME_QUERY),
        normalizer.normalize("आयुष्मान भारत क्या है?", "hi", GOVERNMENT_SCHEME_QUERY),
        normalizer.normalize("What is Ayushman Bharat?", "en", GOVERNMENT_SCHEME_QUERY),
        normalizer.normalize("What is ABPMJ?", "en", GOVERNMENT_SCHEME_QUERY),
        normalizer.normalize("क्या आयुष्मान में 5 लाख तक का इलाज मुफ्त है?", "hi", GOVERNMENT_SCHEME_QUERY),
    ]
    assert len({q["query"] for q in queries}) == 1
    assert all(q["normalized"] for q in queries)


def test_normalizes_hindi_scheme_application_questions_even_when_they_contain_negation() -> None:
    res = normalizer.normalize("मेरे पास आयुष्मान कार्ड नहीं है तो कैसे बनवाएं?", "hi", GOVERNMENT_SCHEME_QUERY)
    assert res["normalized"] is True
    assert "AB PM-JAY" in res["query"]
    assert res["category"] == "pmjay_operations"


@pytest.mark.parametrize(
    ("question", "language"),
    [
        ("Ayushman card kaise banwayein?", "hi-Latn"),
        ("ayushman card kaise bane", "hi-Latn"),
        ("पीएमजे के लिए कैसे अप्लाई कर सकता हूँ?", "hi"),
        ("आयुष्मान कार्ड कैसे बनवाएँ?", "hi"),
        ("How can I apply for an Ayushman card?", "en"),
    ],
)
def test_searches_the_card_application_steps(question: str, language: str) -> None:
    res = normalizer.normalize(question, language, GOVERNMENT_SCHEME_QUERY)
    assert "Beneficiary Identification System" in res["query"]
    assert res["category"] == "pmjay_operations"


def test_does_not_read_jan_dhan_as_pm_jay() -> None:
    res = normalizer.normalize("पीएमजेडीवाई खाता कैसे खोलें?", "hi", GOVERNMENT_SCHEME_QUERY)
    assert "category" not in res
    assert "Beneficiary Identification System" not in res["query"]


def test_does_not_erase_medicine_names_report_values_negation_or_emergency_wording() -> None:
    cases = [
        ("Telma 40 mg kab leni hai?", "hi-Latn", MEDICATION_QUERY),
        ("Meri report mein HbA1c 6.2% hai", "hi-Latn", LAB_RESULT_QUERY),
        ("मुझे सीने में दर्द नहीं है", "hi", GENERAL_HEALTH_QUERY),
        ("I have severe chest pain", "en", GENERAL_HEALTH_QUERY),
    ]
    for question, language, intent in cases:
        assert normalizer.normalize(question, language, intent)["query"] == question


# ---- terminology-resolver.service.spec.ts ---------------------------------------------------------------------------

resolver = TerminologyResolverService()


@pytest.mark.parametrize(
    ("query", "expected_scheme"),
    [
        ("What is Ayushman Bharat?", "PM-JAY"),
        ("Tell me about ABPMJ", "PM-JAY"),
        ("AB-PMJAY kya hai?", "PM-JAY"),
        ("आयुष्मान भारत योजना क्या है?", "PM-JAY"),
        ("5 lakh wala card kaise banega?", "PM-JAY"),
        ("HIMCARE card eligibility", "HIMCARE"),
        ("हिमकेयर योजना के लाभ", "HIMCARE"),
        ("Jan Aushadhi kendra medicines", "PMBJP"),
    ],
)
def test_resolves_to_canonical_scheme(query: str, expected_scheme: str) -> None:
    assert resolver.resolve_canonical_scheme(query) == expected_scheme
    assert resolver.is_direct_scheme_query(query) is True


def test_prevents_false_scheme_unknown_on_direct_canonical_scheme_queries() -> None:
    assert resolver.resolve_scheme_information_type("What is Ayushman Bharat?", "SCHEME_UNKNOWN") == "SCHEME_OVERVIEW"
    assert resolver.resolve_scheme_information_type("ABPMJ kya hai?", None) == "SCHEME_OVERVIEW"
    assert (
        resolver.resolve_scheme_information_type("आयुष्मान कार्ड के लिए कौन से दस्तावेज चाहिए?", "SCHEME_UNKNOWN")
        == "SCHEME_DOCUMENTS"
    )
    assert resolver.resolve_scheme_information_type("आयुष्मान कार्ड कैसे बनवाएं?", "SCHEME_UNKNOWN") == "SCHEME_APPLICATION"


def test_replaces_bureaucratic_acronyms_like_ehcp_and_pmam_with_patient_friendly_terms() -> None:
    assert (
        resolver.sanitize_bureaucratic_terms("आप अधिकृत सरकारी और प्राइवेट अस्पतालों (EHCP) में PMAM से मिल सकते हैं।", "hi")
        == "आप अधिकृत सरकारी और प्राइवेट अस्पतालों में आरोग्य मित्र से मिल सकते हैं।"
    )
    assert (
        resolver.sanitize_bureaucratic_terms(
            "Visit Empanelled Health Care Providers (EHCP) or any EHCP helpdesk.", "en"
        )
        == "Visit approved hospitals or any approved hospitals helpdesk."
    )


@pytest.mark.skip(
    reason="ModularPromptBuilder (src/ai/orchestration/modular-prompt.builder.ts) is ported with the chat orchestrator (group 6)"
)
def test_builds_domain_scoped_prompts_without_forcing_a_30_word_limit_on_visual_answers() -> None:
    raise AssertionError("not ported yet")


# ---- local-semantic-embedding.provider.spec.ts: LocalSemanticEmbeddingProvider worker failures --------------------


@pytest.mark.skip(
    reason="Node worker_threads lifecycle; the Python provider runs inference in-process (no worker to exit)"
)
def test_rejects_a_pending_embedding_when_the_worker_exits_after_ready() -> None:
    raise AssertionError("worker-thread only")


@pytest.mark.skip(reason="Node worker_threads restart/backoff; the Python provider has no worker to restart")
def test_restarts_after_a_post_startup_exit_and_serves_a_later_request() -> None:
    raise AssertionError("worker-thread only")


async def test_propagates_a_native_model_load_error_instead_of_fabricating_a_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = embeddings.LocalSemanticEmbeddingProvider()

    def fail(texts: list[str]) -> list[list[float]]:
        raise RuntimeError("ERR_DLOP_FAILED")

    monkeypatch.setattr(provider, "embed_sync", fail)
    with pytest.raises(HttpError, match="ERR_DLOP_FAILED") as info:
        await provider.generate_embedding("HbA1c")
    assert info.value.status == 503


async def test_rejects_a_model_load_that_never_responds_instead_of_leaving_a_turn_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = embeddings.LocalSemanticEmbeddingProvider()

    def stall(texts: list[str]) -> list[list[float]]:
        time.sleep(0.3)
        return [[0.0] * 384]

    monkeypatch.setattr(provider, "embed_sync", stall)
    monkeypatch.setattr(embeddings, "REQUEST_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(HttpError, match="Local ONNX embedding request timed out"):
        await provider.generate_embedding("MRI")
    await asyncio.sleep(0.35)  # let the abandoned worker thread finish


# ---- port-specific checks of the retrieve() contract --------------------------------------------------------------


def test_vector_literal_and_to_fixed_follow_javascript() -> None:
    assert retrieval.vector_literal([0.1, 1.0, -2.5e-7, 1e21]) == "[0.1,1,-2.5e-7,1e+21]"
    assert retrieval.js_to_fixed_number(0.03125) == 0.0313  # toFixed rounds an exact tie up, Python's format does not
    assert retrieval.js_to_fixed_number(1 - 0.78) == 0.22
    assert math.isnan(retrieval.js_to_fixed_number(math.nan))
    assert retrieval.utf16_len("a😀") == 3


async def test_retrieve_returns_empty_result_without_tenant_or_database() -> None:
    no_tenant = await retrieval.retrieve(object(), "bp", tenant_id="")  # type: ignore[arg-type]
    assert no_tenant["providerType"] == "postgres_pgvector_tenant_required"
    assert list(no_tenant) == [
        "matchedChunks",
        "sources",
        "formattedKnowledgePrompt",
        "retrievedCount",
        "intent",
        "providerType",
        "latencyMs",
    ]
    no_db = await retrieval.retrieve(None, "bp", tenant_id="t")
    assert no_db["providerType"] == "postgres_pgvector_unavailable"
    assert no_db["intent"] == "GENERAL_HEALTH_QUERY"


async def _no_audit(**kwargs: Any) -> None:
    return None


async def test_retrieve_builds_the_old_sql_and_applies_threshold_context_and_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_embedding(text: str) -> list[float]:
        return [0.5, 0.25]

    def row(chunk: str, doc: str, distance: float | None, content: str) -> dict[str, Any]:
        return {
            "chunkId": chunk,
            "documentId": doc,
            "documentVersion": "1",
            "title": f"T-{doc}",
            "content": content,
            "source": "S",
            "language": "en",
            "domain": "clinical",
            "category": "c",
            "metadata": None,
            "languagePreference": 0,
            "cosineDistance": distance,
        }

    query = _FakeQuery(
        [
            row("c1", "d1", 0.1, "x" * 10),
            row("c2", "d1", 0.2, "y" * 5000),  # over the context budget: skipped
            row("c3", "d2", 0.6, "z"),  # below the threshold: skipped
            row("c4", "d2", None, "w"),  # Number(null || 0) = 0, score 1
            row("c5", "d3", 0.15, "v"),  # maxResults reached before this row
        ]
    )
    monkeypatch.setattr(embeddings.local_embeddings, "generate_embedding", fake_embedding)
    monkeypatch.setattr(retrieval, "_query", query)
    monkeypatch.setattr(retrieval, "_audit", _no_audit)

    result = await retrieval.retrieve(
        object(),  # type: ignore[arg-type]
        "bp",
        tenant_id="tenant-one",
        domain="clinical",
        language="hi",
        max_results=2,
        min_relevance_score=0.5,
        state="HARYANA",
        state_match_mode="EXACT",
        role="ASHA",
        intent="GENERAL_HEALTH_QUERY",
    )
    sql, parameters = query.calls[0]
    assert parameters == ["[0.5,0.25]", "tenant-one", "clinical", "ASHA", "HARYANA", "hi", 4]
    assert 'c."tenantId" = $2\n          AND d."tenantId" = $2\n          AND c.domain = $3' in sql
    assert "(c.role = $4 OR c.role IS NULL)" in sql
    assert "AND c.state = $5\n" in sql
    assert 'CASE WHEN c.language = $6 THEN 0 ELSE 1 END AS "languagePreference"' in sql
    assert sql.rstrip().endswith("LIMIT $7;")
    assert [c["chunkId"] for c in result["matchedChunks"]] == ["c1", "c4"]
    assert result["matchedChunks"][0]["relevanceScore"] == 0.9
    assert result["matchedChunks"][1]["distance"] == 0
    assert result["sources"] == [
        {"title": "T-d1", "source": "S", "version": "1", "domain": "clinical"},
        {"title": "T-d2", "source": "S", "version": "1", "domain": "clinical"},
    ]
    assert result["formattedKnowledgePrompt"].startswith("[KNOWLEDGE SOURCE]\nTitle: T-d1\nSource: S (v1)\n")
    assert result["retrievedCount"] == 2
    assert result["providerType"] == "postgres_pgvector"


async def test_retrieve_empty_query_and_nan_limit_are_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "_audit", _no_audit)
    empty = await retrieval.retrieve(object(), "", tenant_id="t")  # type: ignore[arg-type]
    assert empty["providerType"] == "postgres_pgvector_error"

    async def fake_embedding(text: str) -> list[float]:
        return [0.5]

    async def failing_query(db: Any, sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
        assert isinstance(parameters[-1], float) and math.isnan(parameters[-1])
        raise ValueError('invalid input syntax for type bigint: "NaN"')

    monkeypatch.setattr(embeddings.local_embeddings, "generate_embedding", fake_embedding)
    monkeypatch.setattr(retrieval, "_query", failing_query)
    nan = await retrieval.retrieve(object(), "bp", tenant_id="t", max_results=math.nan)  # type: ignore[arg-type]
    assert nan["providerType"] == "postgres_pgvector_error"


async def test_retrieve_uses_development_fixtures_when_rag_is_disabled() -> None:
    from app.core.config import reset_settings

    reset_settings(make_settings(KNOWLEDGE_RAG_ENABLED="false"))
    result = await retrieval.retrieve(None, "metformin dawa", tenant_id="t", max_results=5)
    assert result["providerType"] == "development_fixtures"
    assert [c["documentId"] for c in result["matchedChunks"]] == ["dev-doc-metformin"]
    fallback = await dev_knowledge.retrieve("unrelated words", {"maxResults": 0})
    assert [c["documentId"] for c in fallback["matchedChunks"]] == ["dev-doc-diabetes"]
    everything = await dev_knowledge.retrieve("", {"maxResults": 3})
    assert [c["relevanceScore"] for c in everything["matchedChunks"]] == [0.95, 0.8999999999999999, 0.85]
