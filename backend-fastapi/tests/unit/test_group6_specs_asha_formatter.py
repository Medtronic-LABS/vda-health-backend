"""Group 6: old Jest specs for ASHA education and the patient response formatter, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/ai/education/asha-education.service.spec.ts
- src/conversations/formatters/conversation-response.formatter.spec.ts

The TS ASHA spec builds the service with mocked db/retrieval/verification/audit/AI collaborators. The Python port uses
module-level functions, so the same mocks are patched onto app.modules.chat.asha. The TS identity uses the tenant
'tenant-a'; the port parses the tenant as a UUID for the discovery query (a real tenant is always a UUID), so a UUID
tenant stands in for it here.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateResult, ProviderHealth
from app.modules.chat import asha
from app.modules.chat.formatter import ConversationResponseFormatter, explicitly_requested_language

TENANT = "00000000-0000-0000-0000-00000000000a"
IDENTITY = HostIdentity(partner_id="p", tenant_id=TENANT, external_id="user-a", preferred_language="en")
MODULE = {"id": "doc-a", "title": "ASHA NCD", "version": "1", "source": "official", "chunks": "1", "embeddings": "1"}
PASSED = {"passed": True, "clinicalViolationDetected": False, "unsupportedClaims": []}


def spoken(answer: dict[str, Any] | None) -> str:
    return ConversationResponseFormatter().spoken_text((answer or {}).get("content"))  # type: ignore[arg-type]


class Harness:
    """Mirrors the TS build(): db.query, retrieval.retrieve, verification.evaluateTurn, audit.logEvent, ai.*."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.db_calls = 0
        self.retrieve_calls: list[tuple[str, dict[str, Any]]] = []
        self.retrieve_results: list[Any] = []  # queue (mockResolvedValueOnce); falls back to retrieve_default
        self.retrieve_default: Any = {"matchedChunks": []}
        self.health: ProviderHealth | None = None  # jest.fn() with no value: `.status` of undefined throws
        self.generate_calls: list[str] = []
        self.generate_results: list[dict[str, Any]] = []
        self.generate_default: dict[str, Any] | None = None
        self.verify_calls: list[tuple[Any, ...]] = []
        self.verify_result: dict[str, Any] | None = None
        self.audit_calls: list[dict[str, Any]] = []

    async def _execute(self, *args: Any, **kwargs: Any) -> Any:
        self.db_calls += 1
        rows = self.rows

        class R:
            def mappings(self) -> R:
                return self

            def all(self) -> list[dict[str, Any]]:
                return rows

        return R()

    async def _retrieve(self, db: Any, query: str, **options: Any) -> Any:
        self.retrieve_calls.append((query, options))
        value = self.retrieve_results.pop(0) if self.retrieve_results else self.retrieve_default
        if isinstance(value, Exception):
            raise value
        return value

    def _provider(self) -> Any:
        h = self

        class P:
            async def health_check(self) -> ProviderHealth:
                if h.health is None:
                    raise TypeError("Cannot read properties of undefined (reading 'status')")
                return h.health

            async def generate(self, prompt: str, options: Any = None) -> GenerateResult:
                h.generate_calls.append(prompt)
                value = h.generate_results.pop(0) if h.generate_results else h.generate_default
                if value is None:
                    raise TypeError("Cannot read properties of undefined (reading 'json')")
                return GenerateResult(text="", provider="g", model="m", json=value)

        return P()

    async def _verify(self, *args: Any) -> dict[str, Any]:
        self.verify_calls.append(args)
        if self.verify_result is None:
            raise TypeError("Cannot read properties of undefined (reading 'passed')")
        return self.verify_result

    async def _log(self, db: Any, **kwargs: Any) -> None:
        self.audit_calls.append(kwargs)

    @contextmanager
    def patched(self) -> Iterator[None]:
        class NoDb:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *args: object) -> bool:
                return False

        with (
            mock.patch.object(asha, "retrieve", self._retrieve),
            mock.patch.object(asha, "ai_provider", self._provider),
            mock.patch.object(asha.verification, "evaluate_turn", self._verify),
            mock.patch.object(asha, "log_event", self._log),
            mock.patch.object(asha, "sessionmaker", lambda: lambda: NoDb()),
        ):
            yield

    async def ask(
        self, question: str, identity: HostIdentity = IDENTITY, language: str | None = None
    ) -> dict[str, Any] | None:
        db = mock.Mock()
        db.execute = self._execute
        with self.patched():
            return await asha.maybe_answer(db, question, identity, "corr", language)


def _chunk(chunk_id: str, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "chunkId": chunk_id,
        "documentId": "doc-a",
        "documentVersion": "1",
        "content": content,
        "metadata": metadata if metadata is not None else {},
    }


def _summary(answer: dict[str, Any] | None) -> str:
    assert answer is not None
    return str(answer["content"]["summary"])


async def test_asha_no_published_module_does_not_invent() -> None:
    h = Harness()
    answer = await h.ask("Explain ASHA NCD training")
    assert "do not have enough information" in _summary(answer)
    assert h.retrieve_calls == []
    assert h.generate_calls == []


async def test_asha_leaves_clinical_and_unrelated_to_routing() -> None:
    h = Harness()
    assert await h.ask("Should I change my diabetes medicine dose?") is None
    assert await h.ask("What is ASHA advice for my diabetes medicine dose?") is None
    assert await h.ask("Find a nearby hospital") is None
    assert h.db_calls == 0


@pytest.mark.parametrize(
    "question",
    [
        "डायबिटीज से बचाव के लिए क्या करना चाहिए?",
        "Diabetes se bachav ke liye kya karna chahiye?",
        "What should I do to prevent diabetes?",
        "रोज़ एक्सरसाइज़ करना क्यों ज़रूरी है?",
        "Roz exercise karna kyun zaroori hai?",
        "Why is daily exercise important?",
        "टोबैको और स्मोकिंग से क्या नुकसान होता है?",
        "Tobacco aur smoking se kya nuksan hota hai?",
        "What are the harms of tobacco and smoking?",
        "मुझे डायबिटीज के बारे में सिंपल हिंदी में समझाओ",
        "Mujhe diabetes ke baare mein simple Hindi mein samjhao",
        "Explain diabetes to me in simple words",
        "मुझे डाइट में क्या खाना चाहिए?",
        "Mujhe diet mein kya khana chahiye?",
        "What should I eat in my diet?",
    ],
)
async def test_asha_routes_topic_question(question: str) -> None:
    h = Harness()
    assert await h.ask(question, language="hi") is not None
    assert h.db_calls > 0


async def test_asha_rejects_retrieval_without_evidence() -> None:
    h = Harness([{**MODULE, "title": "ASHA NCD module", "chunks": "2", "embeddings": "2"}])
    answer = await h.ask("What is diabetes?")
    query, options = h.retrieve_calls[0]
    assert query == "What is diabetes?"
    assert options["tenant_id"] == TENANT
    assert options["document_id"] == "doc-a"
    assert options["min_relevance_score"] == 0.55
    assert "do not have enough information" in _summary(answer)


async def test_asha_fails_closed_if_retrieval_unavailable() -> None:
    h = Harness([{**MODULE, "chunks": "2", "embeddings": "2"}])
    h.retrieve_default = RuntimeError("index unavailable")
    assert "do not have enough information" in _summary(await h.ask("Explain ASHA NCD training"))


async def test_asha_accepts_only_verified_cited_answer() -> None:
    h = Harness([{**MODULE, "title": "ASHA NCD module"}])
    h.retrieve_default = {
        "matchedChunks": [
            _chunk(
                "chunk-a",
                "Diabetes is a long-term condition affecting blood sugar.",
                {"page": 2, "section": "NCD basics"},
            )
        ]
    }
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"answer": "Diabetes affects blood sugar.", "usedChunkIds": ["chunk-a"]}
    h.verify_result = PASSED
    answer = await h.ask("What is diabetes?")
    assert "Diabetes affects blood sugar." in _summary(answer)
    prompt = h.generate_calls[0]
    assert "calm, respectful warmth of an ASHA Didi" in prompt
    assert "not a human ASHA, ANM, nurse, or doctor" in prompt
    assert "Do not promise free care, scheme eligibility" in prompt
    assert "at most three short points and under 60 words" in prompt
    assert any(
        c["details"]
        == {
            "citations": [
                {"documentId": "doc-a", "chunkId": "chunk-a", "version": "1", "page": 2, "section": "NCD basics"}
            ]
        }
        for c in h.audit_calls
    )


async def test_asha_does_not_reject_treatment_adherence_mention() -> None:
    h = Harness([MODULE])
    h.retrieve_default = {"matchedChunks": [_chunk("chunk-a", "ASHA workers support treatment adherence.")]}
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"answer": "ASHA workers support treatment adherence.", "usedChunkIds": ["chunk-a"]}
    h.verify_result = PASSED
    answer = await h.ask("What does an ASHA worker do for NCD patients?", language="en")
    assert "treatment adherence" in _summary(answer)


async def test_asha_hindi_bp_upay_keeps_grounded_guidance() -> None:
    h = Harness([MODULE])
    passage = "Reduce salt, eat healthy food, stay active, and avoid tobacco to help control blood pressure."
    h.retrieve_default = {"matchedChunks": [_chunk("bp", passage)]}
    h.health = ProviderHealth("AVAILABLE")
    h.generate_results = [
        {"query": "blood pressure lifestyle control"},
        {
            "answer": "बीपी को संभालने के लिए नमक कम करें। घर के खाने में फल और सब्जियाँ रखें। रोज चलें-फिरें और तंबाकू से बचें।",
            "usedChunkIds": ["bp"],
        },
    ]
    h.verify_result = PASSED
    answer = await h.ask("मुझे BP कंट्रोल करने के लिए क्या उपाय करने चाहिए?", language="hi")
    assert "तंबाकू से बचें" in _summary(answer)
    assert "तंबाकू से बचें" in spoken(answer)
    assert answer is not None and "en" not in answer["content"]
    assert any(c[1] == answer["content"]["summary"] and c[2] == [passage] and c[3] == "corr" for c in h.verify_calls)


async def test_asha_detailed_answer_speech_omits_list_markers() -> None:
    h = Harness([MODULE])
    passage = "Reduce salt. Eat fruits and vegetables. Stay physically active. Avoid tobacco."
    h.retrieve_default = {"matchedChunks": [_chunk("bp", passage)]}
    h.health = ProviderHealth("AVAILABLE")
    long_answer = (
        f"नमस्ते! बीपी के लिए ये कदम अपनाएँ। 1. **नमक कम करें:** {'खाने में नमक घटाएँ। ' * 13} "
        f"2. **फल और सब्जियाँ खाएँ:** {'घर का सादा खाना चुनें। ' * 12} 3. **रोज चलें।** 4. **तंबाकू से बचें।**"
    )
    assert len(long_answer) > 480
    h.generate_results = [{"query": "BP lifestyle advice"}, {"answer": long_answer, "usedChunkIds": ["bp"]}]
    h.verify_result = PASSED
    answer = await h.ask("BP ko control kaise karein?", language="hi")
    summary = _summary(answer)
    assert "तंबाकू से बचें" in summary
    assert "**" not in summary
    assert "\n• नमक कम करें:" in summary
    assert "1." not in spoken(answer)
    assert "तंबाकू से बचें" in spoken(answer)
    assert "•" not in spoken(answer)


async def test_asha_prefers_indexed_bp_lifestyle_section() -> None:
    h = Harness([{**MODULE, "chunks": "2", "embeddings": "2"}])
    follow_up = _chunk("follow-up", "Ensure monthly blood pressure monitoring.")
    lifestyle = _chunk("lifestyle", "Reduce salt, eat fruits and vegetables, stay physically active and avoid tobacco.")
    h.retrieve_results = [{"matchedChunks": [follow_up]}, {"matchedChunks": [lifestyle]}]
    h.health = ProviderHealth("AVAILABLE")
    h.generate_results = [
        {"query": "precautions to control blood pressure"},
        {"answer": "नमक कम करें, अच्छा भोजन खाएँ, चलें-फिरें और तंबाकू से बचें।", "usedChunkIds": ["lifestyle"]},
    ]
    h.verify_result = PASSED
    answer = await h.ask("BP ko control rakhne ke liye kya savdhani rakhein?", language="hi")
    query, options = h.retrieve_calls[1]
    assert query == (
        "ASHA high blood pressure screening management reduce salt physical activity healthy diet avoid tobacco"
    )
    assert options["min_relevance_score"] == 0.55 and options["document_id"] == "doc-a"
    assert _summary(answer) == "नमक कम करें, अच्छा भोजन खाएँ, चलें-फिरें और तंबाकू से बचें।"
    assert any(c[2] == [lifestyle["content"]] and c[3] == "corr" for c in h.verify_calls)


async def test_asha_retrieves_screening_passage_when_direct_query_misses() -> None:
    h = Harness([MODULE])
    screening = _chunk("screening", "High BP may have no symptoms. Screening helps detect it early.")
    h.retrieve_results = [{"matchedChunks": []}, {"matchedChunks": [screening]}]
    h.health = ProviderHealth("AVAILABLE")
    h.generate_results = [
        {"query": "Why high BP screening is done"},
        {
            "answer": "बीपी बढ़ने पर भी लक्षण नहीं दिख सकते। जाँच से इसे जल्दी पता कर सकते हैं।",
            "usedChunkIds": ["screening"],
        },
    ]
    h.verify_result = PASSED
    answer = await h.ask("High BP ka screening kyun hota hai?", language="hi")
    assert len(h.retrieve_calls) == 2
    assert "लक्षण नहीं दिख सकते" in _summary(answer)


async def test_asha_retries_latin_hindi_answer_once() -> None:
    h = Harness([MODULE])
    h.retrieve_default = {
        "matchedChunks": [_chunk("activity", "Physical activity helps maintain healthy body weight.")]
    }
    h.health = ProviderHealth("AVAILABLE")
    h.generate_results = [
        {"query": "physical activity benefits"},
        {"answer": "Roz chalne se vajan sahi rahta hai.", "usedChunkIds": ["activity"]},
        {"answer": "रोज चलने से वजन ठीक रखने में मदद मिलती है।", "usedChunkIds": ["activity"]},
    ]
    h.verify_result = PASSED
    answer = await h.ask("Roz exercise karna kyun zaroori hai?", language="hi")
    assert _summary(answer) == "रोज चलने से वजन ठीक रखने में मदद मिलती है।"
    assert len(h.generate_calls) == 3
    assert any(c[1] == "रोज चलने से वजन ठीक रखने में मदद मिलती है।" and c[3] == "corr" for c in h.verify_calls)


@pytest.mark.parametrize(
    ("question", "english"),
    [
        ("आशा एनसीडी में मधुमेह क्या है?", "What is diabetes in ASHA NCD training?"),
        ("ASHA NCD mein diabetes kya hai?", "What is diabetes in ASHA NCD training?"),
        ("ASHA NCD mein HbA1c 6.2 kya hai?", "What is HbA1c 6.2 in ASHA NCD training?"),
        ("ASHA NCD mein Metformin kya hai?", "What is Metformin in ASHA NCD training?"),
        ("ASHA NCD mein diabetes nahi kya hota hai?", "What is not diabetes in ASHA NCD training?"),
    ],
)
async def test_asha_english_evidence_query(question: str, english: str) -> None:
    h = Harness([MODULE])
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"query": english}
    await h.ask(question, replace(IDENTITY, preferred_language="hi"))
    assert any(
        q == english and o["tenant_id"] == TENANT and o["document_id"] == "doc-a" and o["min_relevance_score"] == 0.55
        for q, o in h.retrieve_calls
    )
    assert len(h.generate_calls) == 1


async def test_asha_fails_closed_when_translation_drops_number_or_negation() -> None:
    h = Harness([MODULE])
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"query": "What is diabetes?"}
    answer = await h.ask("ASHA NCD mein diabetes 6.2 nahi hai?")
    assert "पूरी जानकारी" in _summary(answer)
    assert h.retrieve_calls == []


async def test_asha_answers_in_original_language_with_original_question() -> None:
    h = Harness([MODULE])
    question = "आशा एनसीडी में मधुमेह क्या है?"
    h.retrieve_default = {"matchedChunks": [_chunk("chunk-a", "Diabetes affects blood sugar.")]}
    h.health = ProviderHealth("AVAILABLE")
    h.generate_results = [
        {"query": "What is diabetes in ASHA NCD training?"},
        {"answer": "मधुमेह रक्त शर्करा को प्रभावित करता है।", "usedChunkIds": ["chunk-a"]},
    ]
    h.verify_result = PASSED
    answer = await h.ask(question, replace(IDENTITY, preferred_language="hi"))
    assert "मधुमेह" in _summary(answer)
    assert f"Question: {question}" in h.generate_calls[1]
    assert (question, "मधुमेह रक्त शर्करा को प्रभावित करता है।", ["Diabetes affects blood sugar."], "corr") in h.verify_calls


async def test_asha_fails_closed_when_medicine_name_dropped() -> None:
    h = Harness([MODULE])
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"query": "What is diabetes in ASHA training?"}
    await h.ask("ASHA NCD mein Metformin kya hai?")
    assert h.retrieve_calls == []


async def test_asha_generic_sugar_diet_translates() -> None:
    h = Harness([MODULE])
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"query": "diabetes diet nutrition advice"}
    await h.ask("Sugar ke patient ko khane-peene mein kya dhyan rakhna chahiye?")
    assert any(q == "diabetes diet nutrition advice" and o["min_relevance_score"] == 0.55 for q, o in h.retrieve_calls)


async def test_asha_retries_prevention_query_at_same_threshold() -> None:
    h = Harness([MODULE])
    h.health = ProviderHealth("AVAILABLE")
    h.generate_default = {"query": "preventing diabetes in the community"}
    await h.ask("Diabetes se bachav ke liye kya karna chahiye?")
    query, options = h.retrieve_calls[1]
    assert query == "diabetes prevention risk reduction"
    assert options["min_relevance_score"] == 0.55 and options["document_id"] == "doc-a"


async def test_asha_does_not_translate_unrelated_hindi_question() -> None:
    h = Harness()
    assert await h.ask("मेरा सिर दर्द कर रहा है") is None
    assert h.generate_calls == []
    assert h.retrieve_calls == []


async def test_asha_selected_language_beats_profile_language() -> None:
    h = Harness()
    answer = await h.ask(
        "What does an ASHA worker do for NCD patients?", replace(IDENTITY, preferred_language="hi"), "en"
    )
    assert "enough information" in _summary(answer)


@pytest.mark.parametrize(
    "question",
    [
        "Diabetes se bachav ke liye kya karna chahiye?",
        "BP ko control rakhne ke liye kya savdhani rakhein?",
        "Sugar ke patient ko khane-peene mein kya dhyan rakhna chahiye?",
        "Roz exercise karna kyun zaroori hai?",
        "Tobacco se health ko kya nuksan hota hai?",
        "High BP ka screening kyun hota hai?",
        "What does an ASHA worker do for NCD patients?",
    ],
)
async def test_asha_routes_confirmed_education_question(question: str) -> None:
    h = Harness()
    answer = await h.ask(question)
    assert h.db_calls > 0
    assert h.retrieve_calls == []
    assert answer is not None and answer["intent"] == "ASHA_EDUCATION"
    assert re.search(r"enough information|पूरी जानकारी", _summary(answer))


# ── conversation-response.formatter.spec.ts ──
# "fixed patient replies keep the ASHA voice" scans source files for reply wording. The TS spec scans the TS sources;
# the port scans the string literals of their Python counterparts (via ast, so Python's parenthesised line
# continuations are not mistaken for brackets) plus the string values of the JSON files those load reply texts from.
# Each literal is checked with quotes around it, as it appears in the TS source.

APP = Path(__file__).resolve().parents[2] / "app"
VOICE_FILES = [
    "modules/chat/orchestrator.py",
    "modules/chat/orchestrator_content.py",
    "modules/chat/orchestrator_facility.py",
    "modules/chat/orchestrator_rules.py",
    "modules/chat/orchestrator_support.py",
    "modules/chat/orchestrator_constants.json",
    "modules/chat/asha.py",
    "modules/safety/gate.py",
    "modules/reports/service.py",
    "modules/agents/domain.py",
    "modules/agents/navigation.py",
    "modules/agents/knowledge_mapper.py",
    "modules/agents/agent_messages.json",
]


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


@pytest.mark.parametrize("file", VOICE_FILES)
def test_fixed_replies_keep_asha_voice(file: str) -> None:
    raw = (APP / file).read_text(encoding="utf-8")
    values = (
        list(_strings(json.loads(raw)))
        if file.endswith(".json")
        else [n.value for n in ast.walk(ast.parse(raw)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    )
    texts = [f"'{v}'" for v in values]
    for text in texts:
        assert not re.search(r"(?:सकता|पाया)\s*(?:हूँ|हूं)|समझ नहीं पाया|नहीं (?:कर|दे|बता) सकता[।'\"]", text)
        assert not re.search(r"['\"](?:Abhi|Aapki|Aapke|Yadi aap|Agar aap)\s", text)
        assert not re.search(r"\([^)]*\b(?:108|112)\b[^)]*\)", text)


F = ConversationResponseFormatter()


def test_formatter_simple_answer_and_exact_repeats() -> None:
    simple = F.normalize_generated_content({"summary": "आयुष्मान भारत योजना पात्र परिवारों की मदद करती है।", "sections": []})
    assert simple is not None and simple["sections"] == []
    repeated = F.normalize_generated_content(
        {
            "summary": "पात्रता पहले जाँचें।",
            "sections": [
                {
                    "title": "पात्रता",
                    "body": "पात्रता पहले जाँचें।",
                    "bullets": ["पात्रता पहले जाँचें।", "सरकारी सूची देखें।", "सरकारी सूची देखें।"],
                }
            ],
        }
    )
    assert repeated is not None
    sections = repeated["sections"]
    assert len(sections) == 1
    # TS toEqual treats `body: undefined` as absent
    assert {k: v for k, v in sections[0].items() if v is not None and repr(v) != "undefined"} == {
        "title": "पात्रता",
        "bullets": ["सरकारी सूची देखें।"],
    }


def test_formatter_does_not_expose_hindi_as_english() -> None:
    hindi = "अपनी रिपोर्ट डॉक्टर को दिखाएँ।"
    out = F.format_response(
        response_type="text",
        intent="REPORT_EDUCATION",
        selected_agent="report-reader",
        safety_status="SAFE",
        content={"summary": hindi, "hi": hindi, "en": hindi},
    )
    assert out["content"]["hi"] == hindi
    assert "en" not in out["content"] or out["content"]["en"] is None
    assert out["content"]["summary"] == hindi


def test_formatter_replaces_bureaucratic_acronyms() -> None:
    n = F.normalize_generated_content(
        {
            "summary": "आप अधिकृत अस्पतालों (EHCP) में इलाज करा सकते हैं।",
            "sections": [{"bullets": ["नज़दीकी EHCP पर PMAM से मिलें।"]}],
        }
    )
    assert n is not None
    assert n["summary"] == "आप अधिकृत अस्पतालों में इलाज करा सकते हैं।"
    assert n["sections"][0]["bullets"][0] == "नज़दीकी योजना से जुड़े अस्पताल पर आरोग्य मित्र से मिलें।"


def test_formatter_at_most_three_points() -> None:
    n = F.normalize_generated_content(
        {
            "summary": "बीपी कंट्रोल के लिए:",
            "sections": [{"bullets": ["नमक कम खाएँ।", "रोज़ चलें।", "तंबाकू छोड़ें।", "वज़न ठीक रखें।"]}],
        }
    )
    assert n is not None and len(n["sections"][0]["bullets"]) == 3


def test_formatter_at_most_three_points_across_sections() -> None:
    n = F.normalize_generated_content(
        {
            "summary": "आयुष्मान कार्ड से मदद मिलती है।",
            "sections": [
                {"title": "फ़ायदे", "bullets": ["5 लाख तक इलाज।", "भर्ती का खर्च।"]},
                {"title": "कैसे", "bullets": ["आरोग्य मित्र से मिलें।", "आधार साथ ले जाएँ।"]},
            ],
        }
    )
    assert n is not None
    bullets = [b for s in n["sections"] or [] for b in (s.get("bullets") or [])]
    assert bullets == ["5 लाख तक इलाज।", "भर्ती का खर्च।", "आरोग्य मित्र से मिलें।"]


def _format(content: dict[str, Any], language: str = "hi", input_text: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = F.format_response(
        response_type="text",
        intent=None,
        selected_agent=None,
        safety_status="SAFE",
        content=content,
        language=language,
        input_text=input_text,
    )["content"]
    return out


def test_voice_speaks_summary_and_points() -> None:
    content = _format(
        {
            "summary": "आपकी पर्ची की जाँच कम्युनिटी हेल्थ ऑफिसर (CHO) कर रहे हैं",
            "spoken_summary": "AI ka alag jawab",
            "sections": [{"title": "अगले कदम", "bullets": ["• पुरानी दवाइयाँ लेते रहें।", "जाँच पूरी होने पर फ़ोन पर संदेश आएगा।"]}],
        }
    )
    assert content["spoken_summary"] == (
        "आपकी पर्ची की जाँच कम्युनिटी हेल्थ ऑफिसर कर रहे हैं। पुरानी दवाइयाँ लेते रहें। जाँच पूरी होने पर फ़ोन पर संदेश आएगा।"
    )


def test_voice_reads_facility_names_not_phone() -> None:
    content = _format(
        {
            "summary": "Faridabad में ये सरकारी अस्पताल हैं।",
            "cards": [{"title": "B K Civil Hospital", "value": "Faridabad", "subtitle": "फ़ोन: 0129 222"}],
        }
    )
    assert content["spoken_summary"] == "Faridabad में ये सरकारी अस्पताल हैं। B K Civil Hospital, Faridabad."


def test_voice_profile_language_and_switch_offer() -> None:
    english = _format({"summary": "नमक कम खाएँ।"}, "hi", "How can I control my BP at home?")
    assert re.match(r"^नमक कम खाएँ।", english["summary"])
    assert english.get("sections") is None
    assert "अंग्रेज़ी" in english["patient_text"]
    assert "अंग्रेज़ी" in english["spoken_summary"]
    twice = _format(english, "hi", "How can I control my BP at home?")
    assert len(str(twice["summary"]).split("अंग्रेज़ी")) - 1 == 1
    hindi = _format({"summary": "Eat less salt."}, "en", "BP kaise control karein?")
    assert "Hindi" in hindi["patient_text"]


@pytest.mark.parametrize(
    ("language", "question"),
    [
        ("hi", "बीपी कैसे कंट्रोल करें?"),
        ("hi", "BP kaise control karein?"),
        ("en", "How can I control my BP at home?"),
        ("hi", "MRI"),
    ],
)
def test_voice_no_switch_offer(language: str, question: str) -> None:
    assert _format({"summary": "ok"}, language, question)["patient_text"] == "ok"


@pytest.mark.parametrize(
    ("question", "language"),
    [
        ("मुझे डायबिटीज के बारे में सिंपल हिंदी में समझाओ", "hi"),
        ("Explain BP in simple Hindi", "hi"),
        ("BP ke baare mein English mein batao", "en"),
        ("Tell me in English", "en"),
        ("What is diabetes?", None),
    ],
)
def test_explicitly_requested_language(question: str, language: str | None) -> None:
    assert explicitly_requested_language(question) == language


def test_switch_note_dropped_when_language_requested() -> None:
    from app.core.jsjson import js_stringify

    formatted = ConversationResponseFormatter().format_response(
        response_type="text",
        content={"summary": "डायबिटीज में शुगर बढ़ जाती है।"},
        intent=None,
        selected_agent=None,
        safety_status="SAFE",
        language="en",
        input_text="मुझे डायबिटीज के बारे में सिंपल हिंदी में समझाओ",
    )
    assert "Profile" not in js_stringify(formatted)
