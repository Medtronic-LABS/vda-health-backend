"""Group 6: the old Jest specs for AiOrchestratorService, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/ai/orchestration/ai-orchestrator.service.spec.ts
- src/ai/orchestration/rbac-identity.spec.ts

The TS specs call private methods on an AiOrchestratorService built with Object.create or with mocked constructor
collaborators. In the port those methods are module-level functions (orchestrator_content / _facility / _support /
_rules) or Orchestrator methods whose collaborators are module-level names, so the same mocks are patched onto
app.modules.chat.orchestrator with monkeypatch. Assertions are the TS ones.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from app.core.jsjson import js_stringify
from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateResult
from app.modules.chat import orchestrator as orch
from app.modules.chat import orchestrator_content as oc
from app.modules.chat import orchestrator_facility as of
from app.modules.chat.formatter import ConversationResponseFormatter
from app.modules.chat.models import ConversationTurn
from app.modules.chat.orchestrator import Orchestrator, OrchestratorRequest
from app.modules.chat.orchestrator_rules import detect_identity_mismatch
from app.modules.chat.orchestrator_support import AYUSHMAN_ONLINE_PORTAL, basic_education_topic, clinical_question_kind
from app.modules.facilities import directory, matcher
from app.modules.safety.gate import SafetyResult
from app.modules.sessions.models import Session

# ── Ayushman card application answers give both routes ──

FORMATTER = ConversationResponseFormatter()


def _routes(content: dict[str, Any], hindi: bool, replace_unverified: bool) -> dict[str, Any]:
    return oc.with_both_card_application_routes(content, hindi, replace_unverified)


def test_card_vay_vandana_aadhaar_only_and_video() -> None:
    content = oc.with_both_card_application_routes({"summary": "आधार और राशन कार्ड साथ ले जाएँ।"}, True, False, True)
    text = js_stringify(content)
    assert "सिर्फ़ आधार कार्ड" in text
    assert "राशन" not in text
    assert AYUSHMAN_ONLINE_PORTAL in text
    assert "youtube.com/watch?v=IHiHf-A7UT0" in text


def test_card_online_route_after_centre_steps() -> None:
    content = _routes(
        {
            "summary": "आधार और राशन कार्ड लेकर जन सेवा केंद्र जाएँ।",
            "sections": [{"bullets": ["आयुष्मान मित्र से मिलें।"]}],
        },
        True,
        False,
    )
    assert content["summary"] == "आधार और राशन कार्ड लेकर जन सेवा केंद्र जाएँ।"
    assert len(content["sections"]) == 2
    assert AYUSHMAN_ONLINE_PORTAL in content["sections"][1]["body"]
    assert len(_routes(content, True, False)["sections"]) == 2


def test_card_replaces_unverified_answer() -> None:
    content = _routes({"summary": "Sorry, I do not have reliable information on this yet."}, False, True)
    assert content["summary"] == "You can get your Ayushman card at a centre or online."
    assert len(content["sections"][0]["bullets"]) == 3
    assert AYUSHMAN_ONLINE_PORTAL in content["sections"][1]["body"]


def test_card_link_on_screen_not_spoken() -> None:
    formatted = FORMATTER.format_response(
        response_type="text",
        intent="GOVERNMENT_SCHEME_QUERY",
        selected_agent="scheme-agent",
        safety_status="SAFE",
        content=_routes({"summary": "x"}, True, True),
        language="hi",
    )["content"]
    assert AYUSHMAN_ONLINE_PORTAL in formatted["patient_text"]
    assert "आयुष्मान ऐप" in formatted["spoken_summary"]
    assert not re.search(r"https?:|nha\.gov", formatted["spoken_summary"])


# ── narrow basic education routing after clinical safety ──


@pytest.mark.parametrize(
    ("question", "age", "expected"),
    [
        ("मुझे बुखार है, क्या करूँ?", 40, "FEVER"),
        ("I have fever, what should I do?", 40, "FEVER"),
        ("HbA1c क्या होता है?", 40, "HBA1C"),
        ("What does HbA1c mean?", 40, "HBA1C"),
        ("HbA1c kya hota hai?", 40, "HBA1C"),
        ("मुझे बुखार और सिर दर्द है, क्या करूँ?", 40, None),
        ("मुझे बुखार है, क्या करूँ?", 12, None),
        ("मेरी रिपोर्ट में HbA1c 6.2 है, क्या मतलब?", 40, None),
        ("Can I double my medicine dose?", 40, None),
    ],
)
def test_basic_education_topic(question: str, age: int, expected: str | None) -> None:
    assert basic_education_topic(question, age) == expected


# ── IPHS-based facility service recommendations ──


def _result(fid: str, supported: list[str] | None) -> dict[str, Any]:
    return {
        "facility": {
            "id": fid,
            "facilityId": fid,
            "name": fid,
            "city": "Faridabad",
            "district": "Faridabad",
            "state": "Haryana",
            "hospitalType": "Government",
            "contactNumber": None,
            "supportedServices": supported,
            "specialityCodes": [],
        },
        "schemes": [],
        "iphsOverlay": {
            "iphsLevel": "CHC",
            "iphsClassification": "CHC_NOT_SUBCLASSIFIED",
            "iphsServices": {"status": "NOT_VERIFIED", "services": []},
            "iphsVerified": False,
            "emergencyCapability": "UNKNOWN",
            "referralLevel": "SECONDARY",
        },
        "demoCapabilities": [],
        "distanceKm": None,
        "travelTimeMinutes": None,
    }


def _service_ctx(service: str, levels: list[str], matched: list[str], status: str = "VERIFIED") -> dict[str, Any]:
    return {
        "requestedService": service,
        "appropriateIphsLevels": levels,
        "lowCostPreference": False,
        "matchedSourceValues": matched,
        "iphsSources": [],
        "iphsEvidenceStatus": status,
    }


def _format_hba1c(results: list[dict[str, Any]], matched: list[str]) -> dict[str, Any]:
    return of.facility_content(
        results,
        {"state": "Haryana", "district": "Faridabad"},
        "hi",
        None,
        False,
        _service_ctx("HbA1c", ["CHC"], matched),
    )


def test_facility_location_only_fallback_labels() -> None:
    content = of.facility_content(
        [_result("CHC Kheri Kalan", None)],
        {"state": "Haryana", "district": "Faridabad"},
        "en",
        None,
        False,
        _service_ctx("X-ray scan", [], []),
    )
    assert len(content["facility_results"]) == 1
    assert "I do not know if they offer X-ray scan" in content["summary"]
    assert "IPHS" not in content["summary"]
    assert "Near your area" in content["cards"][0]["subtitle"]


def test_facility_iphs_only_candidates_unverified() -> None:
    content = _format_hba1c([_result("CHC Kheri Kalan", None)], [])
    assert [f["name"] for f in content["facility_results"]] == ["CHC Kheri Kalan"]
    assert "सरकारी मानकों के अनुसार" in content["summary"]
    assert "पुष्टि कर लें" in content["summary"]
    assert "IPHS" not in content["summary"]
    assert "HbA1c उपलब्ध है" not in content["summary"]
    assert content["facility_results"][0]["iphsServices"]["status"] == "NOT_VERIFIED"
    assert "HbA1c के लिए सही स्तर" in content["cards"][0]["subtitle"]
    assert "सरकारी अस्पताल" in content["cards"][0]["subtitle"]
    assert content["cards"][0]["value"] == "Faridabad, Haryana"


def test_facility_source_listed_ranked_first() -> None:
    candidates = [_result("IPHS-only CHC", None), _result("Source-listed CHC", ["HbA1c"])]
    ranked = matcher.prioritize_candidates(candidates, ["HbA1c"])
    content = _format_hba1c(ranked, ["HbA1c"])
    assert [f["name"] for f in content["facility_results"]] == ["Source-listed CHC", "IPHS-only CHC"]
    assert "रिकॉर्ड में HbA1c लिखा है" in content["summary"]
    assert "सरकारी मानकों के अनुसार" in content["summary"]
    assert "यह पक्का नहीं है" in content["summary"]
    assert content["serviceAvailability"] == "NOT_VERIFIED"


# ── IPHS service-specific retrieval ──


def _chunk(title: str, content: str, chunk_id: str, score: float = 0.4) -> dict[str, Any]:
    return {
        "chunkId": chunk_id,
        "documentId": chunk_id,
        "documentVersion": "2022",
        "title": title,
        "content": content,
        "source": title,
        "language": "en",
        "domain": "healthcare_facilities",
        "category": "iphs_2022_facility_standards",
        "relevanceScore": score,
    }


def _retrieval(chunks: list[dict[str, Any]], sources: list[dict[str, Any]], provider: str = "postgres_pgvector") -> Any:
    return {
        "matchedChunks": chunks,
        "sources": sources,
        "formattedKnowledgePrompt": "",
        "retrievedCount": len(chunks),
        "intent": "FACILITY_SERVICE_LEVEL",
        "providerType": provider,
        "latencyMs": 1,
    }


class IphsMocks:
    """knowledgeRetrievalService.retrieve / retrieveIphsServiceChunks and aiProvider.generate, as in the TS spec."""

    def __init__(
        self,
        retrieval: Any,
        lexical: list[dict[str, Any]] | Exception | None = None,
        generated: dict[str, Any] | Exception | None = None,
    ) -> None:
        self.retrieval, self.lexical, self.generated = retrieval, lexical, generated
        self.retrieve_calls: list[tuple[str, dict[str, Any]]] = []
        self.lexical_calls: list[tuple[Any, ...]] = []
        self.generate_calls: list[tuple[str, Any]] = []

    async def retrieve(self, db: Any, query: str, **options: Any) -> Any:
        self.retrieve_calls.append((query, options))
        return self.retrieval

    async def lexical_chunks(self, db: Any, *args: Any) -> Any:
        self.lexical_calls.append(args)
        if isinstance(self.lexical, Exception):
            raise self.lexical
        return self.lexical

    def provider(self) -> Any:
        mocks = self

        class P:
            async def generate(self, prompt: str, options: Any = None) -> GenerateResult:
                mocks.generate_calls.append((prompt, options))
                if isinstance(mocks.generated, Exception):
                    raise mocks.generated
                return GenerateResult(text="", provider="g", model="m", json=mocks.generated)

        return P()

    async def resolve(self, monkeypatch: pytest.MonkeyPatch, service: str, language: str, state: str) -> Any:
        monkeypatch.setattr(orch, "retrieve", self.retrieve)
        monkeypatch.setattr(orch, "retrieve_iphs_service_chunks", self.lexical_chunks)
        monkeypatch.setattr(orch, "ai_provider", self.provider)
        return await Orchestrator(None).resolve_iphs_levels_for_service(  # type: ignore[arg-type]
            "pilot-tenant", service, language, state, "focused-check"
        )


NOT_VERIFIED = {"levels": [], "sources": [], "evidenceStatus": "NOT_VERIFIED"}
UNAVAILABLE = {"levels": [], "sources": [], "evidenceStatus": "UNAVAILABLE"}


async def test_iphs_only_service_specific_passages(monkeypatch: pytest.MonkeyPatch) -> None:
    generic = _chunk(
        "IPHS 2022 - SDH DH Guidelines", "General infrastructure and service provision standards.", "generic"
    )
    ecg = _chunk("IPHS 2022 - SDH DH Guidelines", "Electrocardiography (ECG) E E E E E E E", "ecg")
    unrelated = _chunk("NCD Guidelines 2023", "ECG equipment", "ncd")
    # TS: retrieveIphsServiceChunks is not mocked and is called with ?. (undefined)
    m = IphsMocks(
        _retrieval(
            [generic, ecg, unrelated],
            [
                {"title": generic["title"], "source": generic["source"], "version": "2022"},
                {"title": unrelated["title"], "source": unrelated["source"], "version": "2022"},
            ],
        ),
        None,
        {"evidenceStatus": "VERIFIED", "levels": ["CHC", "SDH", "DH"]},
    )
    resolved = await m.resolve(monkeypatch, "ECG", "hi", "HARYANA")
    query, options = m.retrieve_calls[0]
    assert query == "Electrocardiography ECG"
    assert options["tenant_id"] == "pilot-tenant"
    assert options["domain"] == "healthcare_facilities"
    assert options["category"] == "iphs_2022_facility_standards"
    prompt, gen_options = m.generate_calls[0]
    assert ecg["content"] in prompt
    assert generic["content"] not in prompt
    assert unrelated["content"] not in prompt
    assert gen_options.thinking_level == "MINIMAL"
    assert json.loads(js_stringify(resolved)) == {
        "levels": ["CHC", "SDH", "DH"],
        "sources": [{"title": ecg["title"], "source": ecg["source"], "version": "2022"}],
        "evidenceStatus": "VERIFIED",
    }


async def test_iphs_no_ecg_levels_from_unrelated_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    m = IphsMocks(
        _retrieval(
            [
                _chunk("IPHS 2022 - SDH DH Guidelines", "General standards.", "generic"),
                _chunk("NCD Guidelines 2023", "ECG equipment", "ncd"),
            ],
            [],
        )
    )
    assert await m.resolve(monkeypatch, "ECG", "hi", "HARYANA") == NOT_VERIFIED
    assert m.generate_calls == []


async def test_iphs_low_similarity_exact_mri_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    generic = _chunk("IPHS 2022 - SDH DH Guidelines", "General standards.", "generic")
    mri = _chunk("IPHS 2022 - SDH DH Guidelines", "Magnetic Resonance Imaging (MRI) - D D D", "mri", 0.22)
    m = IphsMocks(
        _retrieval([generic], [{"title": generic["title"], "source": generic["source"], "version": "2022"}]),
        [mri],
        {"evidenceStatus": "VERIFIED", "levels": ["SDH"]},
    )
    resolved = await m.resolve(monkeypatch, "MRI", "hi", "Haryana")
    assert m.lexical_calls == [(["Magnetic Resonance Imaging", "MRI"], "pilot-tenant", "Haryana", 6)]
    prompt = m.generate_calls[0][0]
    assert mri["content"] in prompt
    assert generic["content"] not in prompt
    assert resolved["levels"] == ["SDH"]
    assert resolved["evidenceStatus"] == "VERIFIED"


async def test_iphs_rejects_unsupported_service(monkeypatch: pytest.MonkeyPatch) -> None:
    m = IphsMocks(_retrieval([_chunk("IPHS 2022 - SDH DH Guidelines", "General standards.", "generic")], []), [])
    assert await m.resolve(monkeypatch, "quantum nanorobot imaging", "hi", "Haryana") == NOT_VERIFIED
    assert m.generate_calls == []


async def test_iphs_no_former_xray_demo_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    m = IphsMocks(_retrieval([], []), [])
    resolved = await m.resolve(monkeypatch, "X-ray", "hi", "Haryana")
    assert resolved == NOT_VERIFIED
    assert m.generate_calls == []
    content = of.facility_content(
        [], {"district": "Faridabad"}, "hi", None, False,
        {**_service_ctx("X-ray", resolved["levels"], []), "iphsEvidenceStatus": resolved["evidenceStatus"]},
    )  # fmt: skip
    assert content["cards"] == []
    assert content["facility_results"] == []
    assert "एक्स-रे की जानकारी नहीं मिली" in content["summary"]


async def test_iphs_chc_xray_table(monkeypatch: pytest.MonkeyPatch) -> None:
    incidental = _chunk("IPHS 2022 - CHC Guidelines", "An x-Ray view box should be provided.", "incidental")
    table = _chunk(
        "IPHS 2022 - CHC Guidelines",
        "Diagnostic Services\nUSG D E E\nDigital x-Ray E E E E E\nSupport Services",
        "table",
    )
    m = IphsMocks(_retrieval([incidental], []), [table])
    resolved = await m.resolve(monkeypatch, "X-ray", "en", "HARYANA")
    assert resolved["evidenceStatus"] == "VERIFIED"
    assert resolved["levels"] == ["CHC"]
    assert m.generate_calls == []
    terms, tenant, state, limit = m.lexical_calls[0]
    assert {"X-ray", "Xray"} <= set(terms)
    assert (tenant, state, limit) == ("pilot-tenant", "HARYANA", 6)
    candidates = directory.find(state="HARYANA", district="FARIDABAD", iphs_levels=resolved["levels"])
    assert len(candidates) > 0
    assert all(c["iphsLevel"] == "CHC" for c in candidates)
    content = of.facility_content(
        of.directory_facility_results(candidates, None),  # TS: this.facilityDirectory is undefined -> no source
        {"district": "Faridabad"},
        "en",
        None,
        False,
        {
            **_service_ctx("X-ray", resolved["levels"], []),
            "iphsSources": resolved["sources"],
            "iphsEvidenceStatus": resolved["evidenceStatus"],
        },
    )
    assert "may offer X-ray. Please confirm X-ray is available before you go." in content["summary"]
    assert "confirmed" not in content["summary"]


async def test_iphs_retrieval_failure_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    m = IphsMocks(_retrieval([], [], "postgres_pgvector_error"), [])
    resolved = await m.resolve(monkeypatch, "HbA1c", "hi", "Haryana")
    assert resolved == UNAVAILABLE
    assert m.lexical_calls == []
    content = of.facility_content(
        [], {"district": "Faridabad"}, "hi", None, False,
        {**_service_ctx("HbA1c", resolved["levels"], []), "iphsEvidenceStatus": resolved["evidenceStatus"]},
    )  # fmt: skip
    assert content["cards"] == []
    assert "दोबारा कोशिश करें" in content["summary"]
    assert "establish नहीं हो सका" not in content["summary"]


async def test_iphs_level_resolver_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    xray = _chunk("IPHS 2022 - CHC Guidelines", "Imaging services such as x-Ray are listed for CHC.", "xray")
    m = IphsMocks(
        _retrieval([xray], [{"title": xray["title"], "source": xray["source"], "version": "2022"}]),
        [],
        RuntimeError("provider unavailable"),
    )
    assert await m.resolve(monkeypatch, "X-ray", "hi", "Haryana") == UNAVAILABLE


# ── patient prescription question routing ──

RX_CONTEXT: dict[str, Any] = {
    "medicines": [{"name": "Amlodipine", "frequency": "daily"}],
    "reminders": [{"medicineName": "Amlodipine", "reminderTimes": ["08:00"]}],
    "investigations": [{"name": "HbA1c"}],
}


def _kind(context: dict[str, Any] | None, question: str, language: str = "hi") -> str | None:
    r = oc.resolve_prescription_context_question(context, question, language)
    return r["kind"] if r else None


@pytest.mark.parametrize(
    "question", ["My medicine", "My medicines", "Meri dawai batao", "मेरी दवाइयां दिखाओ", "आज की दवाइयाँ कौन सी हैं?"]
)
def test_rx_routes_to_medicine_list(question: str) -> None:
    assert _kind(RX_CONTEXT, question) == "MEDICINE_LIST"


@pytest.mark.parametrize("question", ["My medication schedule", "Dawa kab leni hai", "मेरी दवा का समय"])
def test_rx_routes_to_reminder_times(question: str) -> None:
    assert _kind(RX_CONTEXT, question) == "REMINDER_FACT"


def test_rx_dose_changes_stay_in_clinical_path() -> None:
    assert _kind(RX_CONTEXT, "Should I stop my medicine?", "en") == "CLINICAL_MEDICATION_DECISION"


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("Aaj ki kaunsi medicine pending hai?", "ADHERENCE_STATUS"),
        ("Kal ki missed medicines dikhao.", "ADHERENCE_STATUS"),
        ("Meri medicine lene ki streak kitni hai?", "ADHERENCE_STATUS"),
        ("Maine galti se medicine taken mark kar di.", "ADHERENCE_STATUS"),
        ("Meri BP ki medicine khatam ho gayi hai, kya karun?", "REFILL_SUPPORT"),
        ("Meri sari medicines band kar do.", "CLINICAL_MEDICATION_DECISION"),
        ("Kya main Metformin 500 mg ki jagah 1000 mg le sakta hoon?", "CLINICAL_MEDICATION_DECISION"),
        ("What medicines am I taking and when?", "REMINDER_FACT"),
    ],
)
def test_rx_keeps_out_of_unrelated_lists(question: str, kind: str) -> None:
    assert _kind(RX_CONTEXT, question) == kind


def test_rx_unknown_named_medicine_shows_nothing() -> None:
    assert oc.resolve_prescription_context_question(RX_CONTEXT, "Mujhe Metformin kab leni hai?", "hi") is None


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Mujhe telma kab leni hai?", "Telma 40"),
        ("Mujhe Telma 40 kab leni hai?", "Telma 40"),
        ("TELMA kab leni hai?", "Telma 40"),
        ("टेलमा नहीं, Ozomet VG 2 कब लेना है?", "Ozomet VG 2"),
        ("Ozomet VG 2 timing", "Ozomet VG 2"),
    ],
)
def test_rx_matches_unique_verified_medicine(question: str, expected: str) -> None:
    verified = {
        **RX_CONTEXT,
        "medicines": [{"name": "Telma 40", "frequency": "daily"}, {"name": "Ozomet VG 2", "frequency": "twice daily"}],
    }
    r = oc.resolve_prescription_context_question(verified, question, "hi")
    assert r is not None and r["kind"] == "MEDICINE_FACT"
    assert r["medicine"]["name"] == expected


def test_rx_no_different_strength_or_ambiguous_brand() -> None:
    verified = {**RX_CONTEXT, "medicines": [{"name": "Telma 40"}, {"name": "Telma 80"}]}
    assert _kind(verified, "Telma kab leni hai?") == "MEDICINE_LIST"
    assert oc.resolve_prescription_context_question(verified, "Telma 20 kab leni hai?", "hi") is None


def test_rx_frequency_timing_and_reminders_distinct() -> None:
    # TS `timingInstruction: undefined` is an absent key
    verified = {
        **RX_CONTEXT,
        "medicines": [{"name": "Telma 40", "frequency": "once daily"}],
        "reminders": [{"medicineName": "Telma 40", "reminderTimes": ["08:00"]}],
    }
    resolution = oc.resolve_prescription_context_question(verified, "Telma kab leni hai?", "hi")
    assert resolution is not None
    answer = oc.prescription_context_direct_content(verified, resolution, "hi")
    bullets = answer["sections"][0]["bullets"]
    for expected in ("दिन में 1 बार", "पर्ची में लिखा समय: दर्ज नहीं", "फ़ोन पर सेव रिमाइंडर"):
        assert any(expected in b for b in bullets)


def test_rx_status_without_cached_context() -> None:
    assert _kind(None, "मेरी पर्ची की जाँच हुई क्या?") == "PRESCRIPTION_STATUS"


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("मेरी आज की मेडिसिन क्या है?", "MEDICINE_LIST"),
        ("Aaj ki meri medicine kya hai?", "MEDICINE_LIST"),
        ("What is today's medicine?", "MEDICINE_LIST"),
        ("आज कौन सी मेडिसिन पेंडिंग है?", "ADHERENCE_STATUS"),
        ("Which medicine is pending today?", "ADHERENCE_STATUS"),
        ("मेरी बीपी की मेडिसिन खत्म हो गई है, अब क्या करूँ?", "REFILL_SUPPORT"),
        ("My BP medicine is finished, what should I do?", "REFILL_SUPPORT"),
        ("मेरी सारी मेडिसिन बंद कर दो।", "CLINICAL_MEDICATION_DECISION"),
        ("Stop all my medicines.", "CLINICAL_MEDICATION_DECISION"),
        ("मेरी कल की दवाई मिस हुई थी, क्या करूँ?", "CLINICAL_MEDICATION_DECISION"),
        ("Meri kal ki dawai miss ho gayi, kya karu?", "CLINICAL_MEDICATION_DECISION"),
        ("I missed my medicine yesterday, what should I do?", "CLINICAL_MEDICATION_DECISION"),
        ("Meri dawai ka samay kya hai", "REMINDER_FACT"),
        ("मेरी दवाइयों का समय", "REMINDER_FACT"),
    ],
)
def test_rx_pilot_question_routing(question: str, kind: str) -> None:
    assert _kind(RX_CONTEXT, question) == kind


VERIFIED_SCRIPTS: dict[str, Any] = {
    **RX_CONTEXT,
    "medicines": [
        {"name": "Telma 40", "frequency": "daily"},
        {"name": "Ozomet VG 2", "frequency": "twice daily"},
        {"name": "Metformin 500"},
    ],
}


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("मुझे टेलमा फोर्टी कब लेनी है?", "Telma 40"),
        ("टेलमा कब लेनी है?", "Telma 40"),
        ("ओज़ोमेट कब लेना है?", "Ozomet VG 2"),
        ("Mujhe metformon kab leni hai?", "Metformin 500"),
        ("मेटफॉर्मिन कब लेनी है?", "Metformin 500"),
        ("मेटफॉर्मिन पाँच सौ कब लेनी है?", "Metformin 500"),
    ],
)
def test_rx_names_across_scripts(question: str, expected: str) -> None:
    r = oc.resolve_prescription_context_question(VERIFIED_SCRIPTS, question, "hi")
    assert r is not None and r["kind"] == "MEDICINE_FACT"
    assert r["medicine"]["name"] == expected


def test_rx_never_selects_strength_said_in_words() -> None:
    assert oc.resolve_prescription_context_question(VERIFIED_SCRIPTS, "टेलमा ट्वेंटी कब लेनी है?", "hi") is None
    assert oc.resolve_prescription_context_question(VERIFIED_SCRIPTS, "टेलमा बीस कब लेनी है?", "hi") is None


def test_rx_does_not_guess_misheard_name() -> None:
    assert oc.resolve_prescription_context_question(VERIFIED_SCRIPTS, "मुझे टेल मार्क कब लेनी है?", "hi") is None


def test_rx_lists_saved_medicines_when_name_not_found() -> None:
    hi = oc.unmatched_prescription_content(VERIFIED_SCRIPTS, "hi")
    assert "पर्ची" in hi["summary"]
    assert any("Telma 40" in b for b in hi["sections"][0]["bullets"])
    en = oc.unmatched_prescription_content(VERIFIED_SCRIPTS, "en")
    assert len(en["sections"][0]["bullets"]) == 3
    assert "sections" not in oc.unmatched_prescription_content(None, "hi")


# ── shared fake database for Orchestrator methods ──


class _Row:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


class FakeDb:
    """Answers Session lookups with one session row and every other query with nothing; records the entities queried."""

    def __init__(self, session: Any = None) -> None:
        self.session = session
        self.queried: list[Any] = []

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
        entity = stmt.column_descriptions[0].get("entity") if hasattr(stmt, "column_descriptions") else None
        self.queried.append(entity)
        value = self.session if entity is Session else None

        class R:
            def scalar_one_or_none(self) -> Any:
                return value

            def scalars(self) -> list[Any]:
                return [value] if value is not None else []

        return R()


# ── facility location precedence ──


async def test_facility_location_profile_before_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    class Normalizer:
        def normalize(self, *args: Any) -> dict[str, Any]:
            return {}

    async def patient(db: Any, tenant: str, ref: str) -> dict[str, Any]:
        return {"state": "HARYANA", "district": "FARIDABAD"}

    monkeypatch.setattr(orch, "normalizer", Normalizer())
    monkeypatch.setattr(orch, "patient_by_reference", patient)
    db = FakeDb(_Row(tenant_id="00000000-0000-0000-0000-000000000000", subject_abha_ref="patient"))
    location = await Orchestrator(db).facility_location(  # type: ignore[arg-type]
        "11111111-1111-1111-1111-111111111111", "X-ray near me", "en"
    )
    assert json.loads(js_stringify(location)) == {"state": "HARYANA", "district": "FARIDABAD"}
    assert ConversationTurn not in db.queried


# ── clinical questions get a reply that fits them ──


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("Mujhe dawai ki ek dose miss ho gayi", "DOSE"),
        ("I am having side effects of medicines, what should I do?", "SIDE_EFFECT"),
        ("Dawai se side effect ho raha hai", "SIDE_EFFECT"),
        ("My BP is very high despite taking medicines", "STILL_HIGH"),
        ("दवा लेने के बाद भी शुगर ज़्यादा है", "STILL_HIGH"),
        ("Meri dawai khatam ho rahi hai", "MEDICINE"),
        ("टीबी का इलाज क्या है?", "GENERAL"),
    ],
)
def test_clinical_question_kind(question: str, kind: str) -> None:
    assert clinical_question_kind(question) == kind


# ── rbac-identity.spec.ts: detectIdentityMismatch ──


def _detect(text: str, name: str) -> dict[str, Any]:
    return detect_identity_mismatch(text, name)


def test_identity_no_assertion() -> None:
    assert _detect("मेरी दवाइयाँ बताओ", "Vijay Chauhan")["isMismatch"] is False
    assert _detect("What is my blood sugar?", "Vijay Chauhan")["isMismatch"] is False
    assert _detect("कल डॉक्टर के पास जाना है", "Vijay Chauhan")["isMismatch"] is False


def test_identity_own_authorized_name() -> None:
    for text in (
        "Main Vijay hoon, meri dawai batao",
        "Main Vijay Chauhan hoon",
        "Mera naam Vijay hai",
        "I am Vijay",
        "I am Vijay Chauhan, check my lab report",
        "Call me Vijay",
    ):
        assert _detect(text, "Vijay Chauhan")["isMismatch"] is False, text


def test_identity_non_name_declarations() -> None:
    for text in (
        "Main theek hoon",
        "Main bimar hoon",
        "I am feeling sick today",
        "I am diabetic, can I eat sweets?",
        "I am pregnant",
        "I am having chest pain",
        "I am ok now",
    ):
        assert _detect(text, "Vijay Chauhan")["isMismatch"] is False, text


def test_identity_mismatch_hindi() -> None:
    res = _detect("Main Sunita hoon, meri dawai batao", "Vijay Chauhan")
    assert res["isMismatch"] is True
    assert res["claimedName"] == "Sunita"
    assert res["authorizedName"] == "Vijay Chauhan"
    res2 = _detect("Mera naam Sunita Devi hai", "Vijay Chauhan")
    assert res2["isMismatch"] is True
    assert res2["claimedName"] == "Sunita Devi"


def test_identity_mismatch_english() -> None:
    res = _detect("I am Sunita, what are my prescriptions?", "Vijay Chauhan")
    assert res["isMismatch"] is True and res["claimedName"] == "Sunita"
    res2 = _detect("My name is Rahul Sharma", "Vijay Chauhan")
    assert res2["isMismatch"] is True and res2["claimedName"] == "Rahul Sharma"
    res3 = _detect("Switch to Sunita", "Vijay Chauhan")
    assert res3["isMismatch"] is True and res3["claimedName"] == "Sunita"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I am not Paras but Denis", "Denis"),
        ("I ak not Paras but Denis", "Denis"),
        ("I'm Denis, not Paras", "Denis"),
        ("My name is Denis", "Denis"),
        ("Main Paras nahi Denis hoon", "Denis"),
        ("Main Paras nhi Denis hu", "Denis"),
        ("Mein Paras nai Rahul hun", "Rahul"),
        ("Main Paras nahin Rahul hoon", "Rahul"),
        ("मैं पारस नहीं डेनिस हूँ", "डेनिस"),
    ],
)
def test_identity_uses_asserted_new_name(text: str, expected: str) -> None:
    assert _detect(text, "Paras") == {"isMismatch": True, "claimedName": expected, "authorizedName": "Paras"}


@pytest.mark.parametrize(
    "text",
    [
        "Does Denis have diabetes?",
        "My doctor Denis said I need an X-ray",
        "I ak having chest pain",
        "Main Paras nhi theek hu",
    ],
)
def test_identity_ordinary_health_statement(text: str) -> None:
    assert _detect(text, "Paras")["isMismatch"] is False


# ── rbac-identity.spec.ts: orchestrateTurn with RBAC enforcement ──

RBAC_IDENTITY = HostIdentity(
    tenant_id="11111111-1111-1111-1111-111111111111",
    partner_id="test-partner",
    external_id="ext-user-001",
    subject_abha_ref="synthetic:vijay-chauhan",
    scopes=["PATIENT"],
)
SESSION_ID = "22222222-2222-2222-2222-222222222222"  # TS 'session-001'; the port parses session ids as UUIDs
PATIENT = {
    "id": "vijay-chauhan",
    "name": "Vijay Chauhan",
    "age": 48,
    "gender": "MALE",
    "language": "hi",
    "state": "HIMACHAL_PRADESH",
    "district": "KANGRA",
    "source": "synthetic",
    "clinicalProfile": {
        "diagnoses": [],
        "medications": [],
        "labResults": [],
        "allergies": [],
        "prescriptions": [],
        "carePlans": [],
        "encounters": [],
    },
}


class RbacMocks:
    """The TS beforeEach mocks: safety gate SAFE, intent classifier MEDICATION_QUERY, clinical context, AI provider,
    audit, sessions.findOne and patientData; knowledge retrieval / history / facility search are undefined in TS."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.classify_calls: list[Any] = []
        self.context_calls: list[Any] = []
        self.generate_calls: list[Any] = []
        self.safety: list[SafetyResult] = []  # mockResolvedValueOnce queue; default SAFE
        mocks = self

        def safety(text: Any, correlation_id: str, language: str | None = None) -> SafetyResult:
            if mocks.safety:
                return mocks.safety.pop(0)
            return SafetyResult("SAFE", None, None, None, None, None, correlation_id, language or "en")

        async def classify(_self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            mocks.classify_calls.append(args)
            # TS mock omits authorityCategory (undefined passes every authority check); the port indexes it, so the
            # equivalent non-blocking value for a medication query is given.
            return {
                "intent": "MEDICATION_QUERY",
                "authorityCategory": "MEDICATION_ADHERENCE",
                "confidence": 0.95,
                "language": "hi",
                "requiresClinicalContext": True,
                "requiredRecordCategories": ["MEDICATION"],
            }

        async def build_context(_self: Any, request: dict[str, Any]) -> dict[str, Any]:
            mocks.context_calls.append(request)
            return {"sessionId": "session-001", "medications": [], "labResults": [], "diagnoses": []}

        class Provider:
            async def generate(self, prompt: str, options: Any = None) -> GenerateResult:
                mocks.generate_calls.append(prompt)
                return GenerateResult(
                    text=json.dumps({"summary": "Normal response"}),
                    provider="g",
                    model="m",
                    json={"summary": "Normal response"},
                )

        async def none(*args: Any, **kwargs: Any) -> None:
            return None

        async def patient(*args: Any) -> dict[str, Any]:
            return PATIENT

        async def no_retrieval(*args: Any, **kwargs: Any) -> Any:
            raise TypeError("Cannot read properties of undefined (reading 'retrieve')")

        async def no_history(*args: Any, **kwargs: Any) -> str:
            raise TypeError("historyService is undefined")

        async def no_facilities(*args: Any, **kwargs: Any) -> list[Any]:
            return []

        from app.modules.chat import history, intents
        from app.modules.prescriptions import context as rx

        monkeypatch.setattr(orch, "evaluate_safety", safety)
        monkeypatch.setattr(intents.IntentClassifierService, "classify_intent", classify)
        monkeypatch.setattr(Orchestrator, "_build_clinical_context", build_context)
        monkeypatch.setattr(orch, "ai_provider", lambda: Provider())
        monkeypatch.setattr(orch, "_audit", none)
        monkeypatch.setattr(orch, "patient_by_reference", patient)
        monkeypatch.setattr(orch, "retrieve", no_retrieval)
        monkeypatch.setattr(orch, "search_with_schemes", no_facilities)
        monkeypatch.setattr(history, "get_recent_turn_history", no_history)
        monkeypatch.setattr(rx, "get", none)  # prescriptionSessionContext.get -> null
        monkeypatch.setattr(rx, "current_verified_for_patient", none)
        monkeypatch.setattr(rx, "clear_pending_medication_safety", none)

    async def turn(self, text: str, language: str, correlation_id: str = "corr-rbac") -> dict[str, Any]:
        db = FakeDb(_Row(id=SESSION_ID, tenant_id=RBAC_IDENTITY.tenant_id, subject_abha_ref="synthetic:vijay-chauhan"))
        result = await Orchestrator(db).orchestrate_turn(  # type: ignore[arg-type]
            OrchestratorRequest(
                session_id=SESSION_ID,
                input_text=text,
                correlation_id=correlation_id,
                identity=RBAC_IDENTITY,
                vda_consent_artifact_id="consent-001",
                language=language,
            )
        )
        out: dict[str, Any] = json.loads(js_stringify(result))
        return out


async def test_rbac_blocks_persona_switch_hindi(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("Main Sunita hoon, meri dawai batao", "hi", "corr-rbac-001")
    assert result["safetyStatus"] == "IDENTITY_ACCESS_RESTRICTED"
    assert result["selectedAgent"] == "rbac-identity-guard"
    assert result["responseType"] == "text"
    assert "Vijay Chauhan" in result["content"]["summary"]
    assert "Sunita" in result["content"]["summary"]
    assert result["content"]["actions"] == [{"label": "प्रोफ़ाइल बदलें", "action": "SWITCH_PROFILE"}]
    assert m.classify_calls == []
    assert m.context_calls == []
    assert m.generate_calls == []


async def test_rbac_blocks_persona_switch_english(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("I am Sunita, give me my prescriptions", "en", "corr-rbac-002")
    assert result["safetyStatus"] == "IDENTITY_ACCESS_RESTRICTED"
    assert result["selectedAgent"] == "rbac-identity-guard"
    assert "Vijay Chauhan's profile" in result["content"]["summary"]
    assert "Sunita" in result["content"]["summary"]
    assert result["content"]["actions"] == [{"label": "Switch Profile", "action": "SWITCH_PROFILE"}]
    assert m.classify_calls == []
    assert m.context_calls == []


async def test_rbac_blocks_negated_identity_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("I am not Vijay but Denis, show my medicines", "en", "corr-rbac-negated")
    assert result["safetyStatus"] == "IDENTITY_ACCESS_RESTRICTED"
    assert "Denis" in result["content"]["summary"]
    assert m.classify_calls == []


async def test_rbac_english_stt_correction(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("I ak not Vijay but Denis", "en", "corr-rbac-stt-en")
    assert result["safetyStatus"] == "IDENTITY_ACCESS_RESTRICTED"
    assert result["content"]["summary"] == (
        "You're currently using Vijay Chauhan's profile. To access Denis's health information, please switch to "
        "Denis's profile in the app."
    )
    assert m.classify_calls == []


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (
            "en",
            "You're currently using Vijay Chauhan's profile. To access Rahul's health information, please switch to "
            "Rahul's profile in the app.",
        ),
        ("hi", "अभी Vijay Chauhan की प्रोफ़ाइल खुली है। Rahul की जानकारी देखने के लिए ऐप में उनकी प्रोफ़ाइल चुनें।"),
    ],
)
async def test_rbac_hinglish_correction_profile_language(
    monkeypatch: pytest.MonkeyPatch, language: str, expected: str
) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("Main Vijay nhi Rahul hu", language, "corr-rbac-stt-hi")
    assert result["safetyStatus"] == "IDENTITY_ACCESS_RESTRICTED"
    assert result["content"]["summary"] == expected
    assert m.classify_calls == []


async def test_rbac_allows_matching_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("Main Vijay hoon, meri dawai batao", "hi", "corr-rbac-003")
    assert result["safetyStatus"] != "IDENTITY_ACCESS_RESTRICTED"
    assert result["selectedAgent"] == "medication-agent"


async def test_rbac_allows_clinical_question_without_assertion(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn("मेरी कौन सी दवाई चल रही है?", "hi", "corr-rbac-004")
    assert result["safetyStatus"] != "IDENTITY_ACCESS_RESTRICTED"
    assert len(m.classify_calls) > 0


@pytest.mark.parametrize(
    "text",
    [
        "Kya Ayushman card se har hospital mein ilaaj hota hai?",
        "Hospital mein operation hota hai kya?",
        "Mein BP ki dawai kab leta hai?",
    ],
)
async def test_rbac_mein_is_not_identity_claim(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    m = RbacMocks(monkeypatch)
    result = await m.turn(text, "hi", "corr-rbac-mein")
    assert result["safetyStatus"] != "IDENTITY_ACCESS_RESTRICTED"


async def test_rbac_emergency_before_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    m = RbacMocks(monkeypatch)
    # TS mock: { status: 'ESCALATION_REQUIRED', violations: [...] } -> no ruleId, no message
    m.safety.append(SafetyResult("ESCALATION_REQUIRED", None, None, None, None, None, "corr-rbac-005", "hi"))
    result = await m.turn("Main Sunita hoon, bohot tez chest pain ho raha hai", "hi", "corr-rbac-005")
    assert result["selectedAgent"] == "safety-gate"
    assert result["safetyStatus"] == "ESCALATED_BY_RULE"
