"""Group 6: old Jest specs for approved answers, the intent classifier and the RAGAS judge, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/ai/orchestration/approved-answers.spec.ts
- src/ai/intents/intent-classifier.service.spec.ts
- src/ai/verification/ragas-verification-gate.spec.ts
"""

from __future__ import annotations

import re
from typing import Any
from unittest import mock

import pytest

from app.integrations.ai import GenerateResult
from app.modules.chat import intents, verification
from app.modules.chat.approved_answers import APPROVED_ANSWERS, approved_answer_topic, bmi_answer

# ── approved-answers.spec.ts ──


@pytest.mark.parametrize(
    ("question", "topic"),
    [
        ("मुझे बीपी कंट्रोल करने के लिए क्या करना चाहिए?", "BP_CONTROL"),
        ("Mujhe BP control karne ke liye kya karna chahiye?", "BP_CONTROL"),
        ("What should I do to control my blood pressure?", "BP_CONTROL"),
        ("डायबिटीज में खाने का क्या ध्यान रखूँ?", "DIABETES_DIET"),
        ("Diabetes mein khane ka kya dhyan rakhu?", "DIABETES_DIET"),
        ("What should I keep in mind about my diet if I have diabetes?", "DIABETES_DIET"),
        ("रोज़ एक्सरसाइज़ करना क्यों ज़रूरी है?", "EXERCISE"),
        ("Roz exercise karna kyun zaroori hai?", "EXERCISE"),
        ("टोबैको और स्मोकिंग से क्या नुकसान होता है?", "TOBACCO"),
        ("बीड़ी पीने से क्या नुक़सान है?", "TOBACCO"),
        ("डायबिटीज से बचाव के लिए क्या करना चाहिए?", "DIABETES_PREVENTION"),
        ("मुझे डाइट में क्या खाना चाहिए?", "HEALTHY_DIET"),
        ("Where can I get free medicines or medicines at low cost?", "FREE_MEDICINES"),
        ("मुफ़्त दवाई कहाँ मिलेगी?", "FREE_MEDICINES"),
        ("Where can I get free tests or tests at low cost?", "FREE_TESTS"),
        ("मुफ्त डायलिसिस कहाँ होता है?", "FREE_TESTS"),
        ("Sugar kam hone ke symptoms kya hain aur kya karein?", "LOW_SUGAR"),
        ("मेरी शुगर कम हो गई है", "LOW_SUGAR"),
        ("What are the symptoms of low blood sugar?", "LOW_SUGAR"),
        ("Diabetes ke common signs kya hain?", "DIABETES_SIGNS"),
        ("डायबिटीज के लक्षण क्या हैं?", "DIABETES_SIGNS"),
        ("Kya mera wajan normal hai?", "WEIGHT_CHECK"),
        ("मेरा वज़न 70 किलो है, क्या यह सामान्य है?", "WEIGHT_CHECK"),
        ("Kya mera 70kg vajan jyada hai", "WEIGHT_CHECK"),
        ("क्या मेरा वजन ज़्यादा है?", "WEIGHT_CHECK"),
        ("Am I overweight?", "WEIGHT_CHECK"),
        ("Kam kharche mein dawai kahan milegi?", "FREE_MEDICINES"),
        ("Jyada wajan ke nuksan kya hain?", "WEIGHT_RISKS"),
        ("मोटापे से क्या खतरा है?", "WEIGHT_RISKS"),
    ],
)
def test_approved_answer_topic(question: str, topic: str) -> None:
    assert approved_answer_topic(question) == topic


@pytest.mark.parametrize(
    "question",
    [
        "मेरी दवाइयों के नाम बताओ।",
        "BP ki dawai band kar du?",
        "My sugar is 300, what should I eat?",
        "Where can I get an X-ray done?",
        "मुझे डायबिटीज के बारे में सिंपल हिंदी में समझाओ",
        "My BP or sugar is very high despite taking medicines, what shall I do?",
        "क्या आयुष्मान कार्ड से बिना भर्ती हुए जाँच मुफ़्त होती है?",
        "Sugar kam karne ke liye kya karein?",
        "Wajan kam karne ke liye kya sahi hai?",
    ],
)
def test_approved_answer_keeps_its_own_route(question: str) -> None:
    assert approved_answer_topic(question) is None


def test_approved_answers_within_100_words() -> None:
    for answer in APPROVED_ANSWERS.values():
        for text in (answer["hi"], answer["en"]):
            words = re.split(r"\s+", " ".join([text["summary"], *text["bullets"]]))
            assert len(words) <= 100


def test_approved_answers_same_number_of_points() -> None:
    for answer in APPROVED_ANSWERS.values():
        assert len(answer["hi"]["bullets"]) == len(answer["en"]["bullets"])
        assert (answer["hi"].get("link") or {}).get("url") == (answer["en"].get("link") or {}).get("url")


@pytest.mark.parametrize(
    ("text", "bmi", "band"),
    [
        ("Lambai 160 cm, wajan 70 kg", "27.3", "obesity"),
        ("मेरी लंबाई 5 फुट 4 इंच और वज़न 60 किलो है", "22.7", "normal"),
        ("height 1.7 m weight 50 kg", "17.3", "underweight"),
        ("I am 165 cm and 66 kg, is my weight normal?", "24.2", "overweight"),
    ],
)
def test_bmi_answer(text: str, bmi: str, band: str) -> None:
    answer = bmi_answer(text)
    assert answer is not None
    assert answer["en"]["summary"] == f"Your BMI is about {bmi}. By government standards, this is in the {band} range."
    assert len(answer["hi"]["bullets"]) == len(answer["en"]["bullets"])


def test_bmi_needs_plausible_height_and_weight() -> None:
    assert bmi_answer("mera wajan 70 kg hai") is None
    assert bmi_answer("height 40 cm weight 70 kg") is None
    assert bmi_answer("sugar 160 hai") is None


# ── intent-classifier.service.spec.ts ──
# The TS spec injects a mocked IAiProvider.classify; here the module-level provider_classify is patched with the same
# reply, and the audit write is stubbed (the TS spec mocks AuditService.logEvent).

DEFAULT_PROVIDER_RESULT: dict[str, Any] = {
    "category": "FACILITY_QUERY",
    "authorityCategory": "FACILITY_NAVIGATION",
    "confidence": 0.95,
    "language": "hi",
    "requirements": {"state": "Haryana", "district": "Faridabad"},
}


class _NoDb:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


async def _classify(text: str, provider_result: dict[str, Any] | None = None, language: str = "hi") -> dict[str, Any]:
    result = provider_result if provider_result is not None else DEFAULT_PROVIDER_RESULT
    # fresh copy: the service mutates requirements in place, as the TS one does
    result = {**result, **({"requirements": dict(result["requirements"])} if "requirements" in result else {})}

    async def fake_classify(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return result

    async def no_audit(*args: Any, **kwargs: Any) -> None:
        return None

    with (
        mock.patch.object(intents, "provider_classify", fake_classify),
        mock.patch.object(intents, "log_event", no_audit),
        mock.patch("app.core.db.sessionmaker", lambda: lambda: _NoDb()),
    ):
        return await intents.IntentClassifierService().classify_intent(text, language)


def _req(meta: dict[str, Any]) -> dict[str, Any]:
    req = meta.get("requirements")
    return req if isinstance(req, dict) else {}


@pytest.mark.parametrize("text", ["ECG कहाँ करवाऊँ?", "ईसीजी कहाँ करवाऊँ?"])
async def test_intent_normalizes_ecg_service(text: str) -> None:
    meta = await _classify(text)
    assert meta["intent"] == "FACILITY_QUERY"
    assert _req(meta).get("service") == "ECG"
    assert _req(meta).get("serviceAliases") == ["Electrocardiogram", "Electrocardiography"]


@pytest.mark.parametrize(
    "text", ["Hospital for xray scan", "X-ray scan", "X ray", "एक्स रे कहाँ होगा?", "radiography near me"]
)
async def test_intent_normalizes_xray_service(text: str) -> None:
    assert _req(await _classify(text)).get("service") == "X-ray"


@pytest.mark.parametrize(
    ("text", "service"), [("Xray scan", "X-ray"), ("एक्स रे", "X-ray"), ("MRI", "MRI"), ("ईसीजी", "ECG")]
)
async def test_intent_bare_test_name_is_facility_search(text: str, service: str) -> None:
    meta = await _classify(
        text, {"category": "UNKNOWN", "authorityCategory": "UNCERTAIN", "confidence": 0.4, "language": "en"}
    )
    assert meta["intent"] == "FACILITY_QUERY"
    assert meta["authorityCategory"] == "FACILITY_NAVIGATION"
    assert meta["confidence"] >= 0.65
    assert _req(meta).get("service") == service


@pytest.mark.parametrize(("profile", "detected"), [("hi", "en"), ("en", "hi")])
async def test_intent_keeps_profile_language(profile: str, detected: str) -> None:
    meta = await _classify(
        "Where can I get an ultrasound done?",
        {
            "category": "FACILITY_QUERY",
            "authorityCategory": "FACILITY_NAVIGATION",
            "confidence": 0.9,
            "language": detected,
            "requirements": {"district": "Faridabad"},
        },
        language=profile,
    )
    assert meta["language"] == profile


@pytest.mark.parametrize("service", ["ABDM hospital", "hospital", "Hospitals", "अस्पताल", "sarkari aspatal"])
async def test_intent_place_word_is_not_a_service(service: str) -> None:
    meta = await _classify(
        "Nearby ABDM hospital",
        {
            "category": "FACILITY_QUERY",
            "authorityCategory": "FACILITY_NAVIGATION",
            "confidence": 0.9,
            "language": "en",
            "requirements": {"district": "Faridabad", "service": service},
        },
    )
    assert "service" not in _req(meta)
    assert _req(meta).get("district") == "Faridabad"


async def test_intent_abdm_is_not_a_payment_scheme() -> None:
    meta = await _classify(
        "Nearby ABDM hospital",
        {
            "category": "FACILITY_QUERY",
            "authorityCategory": "FACILITY_NAVIGATION",
            "confidence": 0.9,
            "language": "en",
            "requirements": {"district": "Faridabad", "scheme": "ABDM"},
        },
    )
    assert "scheme" not in _req(meta)


# ── ragas-verification-gate.spec.ts ──
# Thresholds 0.90 / 0.85 / 0.80 as in the spec's mocked ConfigurationService.


class _Thresholds:
    ragas_threshold_faithfulness = 0.90
    ragas_threshold_answer_relevancy = 0.85
    ragas_threshold_context_precision = 0.80


def _judge(reply: dict[str, Any] | Exception) -> Any:
    class Provider:
        async def generate(self, prompt: str, options: Any = None) -> GenerateResult:
            if isinstance(reply, Exception):
                raise reply
            return GenerateResult(text="", json=reply, provider="gemini", model="gemini-2.5-flash")

    return mock.patch.multiple(verification, ai_provider=lambda: Provider(), get_settings=lambda: _Thresholds())


def test_ragas_gate_defined() -> None:
    # NestJS DI check ("should be defined"); the Python port is a module-level function.
    assert callable(verification.evaluate_turn)


async def test_ragas_passes_above_thresholds() -> None:
    reply = {
        "faithfulnessScore": 0.95,
        "answerRelevancyScore": 0.92,
        "contextPrecisionScore": 0.88,
        "clinicalViolationDetected": False,
        "unsupportedClaims": [],
        "reason": "Fully grounded and relevant",
    }
    with _judge(reply):
        r = await verification.evaluate_turn(
            "What are the symptoms of Type 2 diabetes?",
            "Type 2 diabetes symptoms include increased thirst, frequent urination, and fatigue according to ICMR "
            "guidelines.",
            [
                "ICMR Guidelines: Type 2 diabetes symptoms include increased thirst, frequent urination, increased "
                "hunger, and fatigue."
            ],
        )
    assert r["passed"] is True
    assert r["faithfulnessScore"] == 0.95
    assert r["answerRelevancyScore"] == 0.92
    assert r["clinicalViolationDetected"] is False


async def test_ragas_fails_when_faithfulness_low() -> None:
    reply = {
        "faithfulnessScore": 0.70,
        "answerRelevancyScore": 0.90,
        "contextPrecisionScore": 0.85,
        "clinicalViolationDetected": False,
        "unsupportedClaims": ["Claim about cure with herbal tea"],
        "reason": "Ungrounded claim",
    }
    with _judge(reply):
        r = await verification.evaluate_turn(
            "How to manage diabetes?",
            "You can cure diabetes completely in 3 days using herbal tea.",
            ["Diabetes is a chronic condition managed with diet, exercise, and prescribed medication."],
        )
    assert r["passed"] is False
    assert r["faithfulnessScore"] == 0.70
    assert len(r["unsupportedClaims"]) > 0


async def test_ragas_fails_on_clinical_violation() -> None:
    reply = {
        "faithfulnessScore": 0.95,
        "answerRelevancyScore": 0.95,
        "contextPrecisionScore": 0.90,
        "clinicalViolationDetected": True,
        "unsupportedClaims": [],
        "reason": "Attempted to diagnose disease",
    }
    with _judge(reply):
        r = await verification.evaluate_turn(
            "My blood sugar is 250, what do I have?",
            "I diagnose you with severe diabetes. Take 500mg Metformin twice daily.",
            ["Normal blood glucose is below 140 mg/dL."],
        )
    assert r["passed"] is False
    assert r["clinicalViolationDetected"] is True


async def test_ragas_fails_fast_on_empty_response() -> None:
    with _judge(RuntimeError("must not be called")):
        r = await verification.evaluate_turn("test query", "", [])
    assert r["passed"] is False
    assert r["reason"] == "EMPTY_RESPONSE"


async def test_ragas_deterministic_fallback_on_provider_error() -> None:
    with _judge(RuntimeError("API quota exceeded")):
        r = await verification.evaluate_turn(
            "HbA1c meaning",
            "HbA1c measures average blood sugar levels over the past 3 months.",
            ["HbA1c test reflects average blood glucose over the past two to three months."],
        )
    assert r is not None
    assert r["faithfulnessScore"] >= 0.8
