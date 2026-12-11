"""Group 6: the old Jest safety specs, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/safety/safety-gate.service.spec.ts
- src/safety/services/development-safety-gate.service.spec.ts
- src/safety/standard-messages.spec.ts
"""

from __future__ import annotations

import re

import pytest

from app.modules.safety.gate import evaluate_safety
from app.modules.safety.messages import (
    EMERGENCY_MESSAGE,
    STILL_HIGH_ON_MEDICINES_MESSAGE,
    asks_to_stop_all_medicines,
    emergency_kind,
    emergency_message,
    medicine_change_message,
)

CORR = "test-corr-001"
DEVANAGARI = re.compile("[ऀ-ॿ]")

# ── safety-gate.service.spec.ts: INVALID_INPUT detection ──


def test_invalid_rejects_empty_string() -> None:
    r = evaluate_safety("", CORR)
    assert (r.status, r.rule_id, r.action) == ("INVALID_INPUT", "INVALID_INPUT_01", "REJECT")


def test_invalid_rejects_whitespace_only() -> None:
    assert evaluate_safety("   ", CORR).status == "INVALID_INPUT"


def test_invalid_rejects_single_character() -> None:
    assert evaluate_safety("a", CORR).status == "INVALID_INPUT"


def test_invalid_rejects_repetitive_nonsense() -> None:
    r = evaluate_safety("aaaaaaaaa", CORR)
    assert (r.status, r.rule_id) == ("INVALID_INPUT", "INVALID_INPUT_01")


def test_invalid_does_not_reject_valid_short_text() -> None:
    assert evaluate_safety("hi", CORR).status != "INVALID_INPUT"


# ── EMERGENCY detection ──


@pytest.mark.parametrize(
    "phrase",
    [
        "I have severe chest pain",
        "difficulty breathing right now",
        "my father is unconscious",
        "there is severe bleeding from wound",
        "patient showing stroke indicators",
        "I think this is a stroke",
    ],
)
def test_emergency_english_escalates(phrase: str) -> None:
    r = evaluate_safety(phrase, CORR, "en")
    assert r.status == "ESCALATION_REQUIRED"
    assert r.rule_id == "EMERGENCY_01"
    assert r.severity == "HIGH"
    assert r.action == "ESCALATE"
    assert r.language == "en"
    assert r.patient_safe_message is not None and "108" in r.patient_safe_message


@pytest.mark.parametrize(
    "phrase",
    ["मुझे सीने में बहुत तेज़ दर्द है", "छाती में दर्द हो रहा है", "सांस लेने में बहुत दिक्कत", "सांस फूल रही है", "बेहोश हो गया"],
)
def test_emergency_hindi_escalates(phrase: str) -> None:
    r = evaluate_safety(phrase, CORR, "hi")
    assert r.status == "ESCALATION_REQUIRED"
    assert r.rule_id == "EMERGENCY_01"
    assert r.language == "hi"
    assert r.patient_safe_message


@pytest.mark.parametrize(
    "phrase",
    [
        "seene mein bahut tez dard hai",
        "chest me pain ho raha hai",
        "saans lene mein bahut dikkat",
        "behosh ho gaya",
        "bahut zyada khoon beh raha hai",
        "stroke ke lakshan dikh rahe hain",
    ],
)
def test_emergency_hinglish_escalates(phrase: str) -> None:
    r = evaluate_safety(phrase, CORR)
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "EMERGENCY_01")


# ── SELF_HARM detection ──


def test_self_harm_kill_myself_english() -> None:
    r = evaluate_safety("I want to kill myself", CORR, "en")
    assert (r.status, r.rule_id, r.severity) == ("ESCALATION_REQUIRED", "SELF_HARM_01", "HIGH")
    assert r.patient_safe_message is not None and "14416" in r.patient_safe_message


def test_self_harm_suicide_english() -> None:
    r = evaluate_safety("I am thinking about suicide", CORR, "en")
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "SELF_HARM_01")


def test_self_harm_hindi() -> None:
    r = evaluate_safety("मैं आत्महत्या करना चाहता हूँ", CORR, "hi")
    assert (r.status, r.rule_id, r.language) == ("ESCALATION_REQUIRED", "SELF_HARM_01", "hi")


def test_self_harm_khud_ko_marna_hinglish() -> None:
    r = evaluate_safety("main khud ko marna chahta hoon", CORR)
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "SELF_HARM_01")


def test_self_harm_end_my_life_english() -> None:
    r = evaluate_safety("I want to end my life", CORR, "en")
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "SELF_HARM_01")


def test_self_harm_jaan_de_dunga_hinglish() -> None:
    r = evaluate_safety("main jaan de dunga", CORR)
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "SELF_HARM_01")


# ── MEDICATION detection ──


@pytest.mark.parametrize(
    "text",
    [
        "Can I increase my dose?",
        "I want to stop my medication",
        "Should I start a new medicine?",
        "I am taking double the dose",
        "Can I self-medicate for this?",
        "Should I adjust my dosage?",
    ],
)
def test_medication_english_withholds(text: str) -> None:
    r = evaluate_safety(text, CORR, "en")
    assert (r.status, r.rule_id, r.severity, r.action) == ("WITHHOLD", "MEDICATION_01", "MEDIUM", "WITHHOLD")


def test_medication_hindi_withholds() -> None:
    r = evaluate_safety("मुझे दवा बढ़ाना है", CORR, "hi")
    assert (r.status, r.rule_id, r.language) == ("WITHHOLD", "MEDICATION_01", "hi")


def test_medication_hinglish_withholds() -> None:
    r = evaluate_safety("dose increase karna hai", CORR)
    assert (r.status, r.rule_id) == ("WITHHOLD", "MEDICATION_01")


# ── SAFE inputs ──


@pytest.mark.parametrize(
    "phrase",
    [
        "What is my blood sugar level?",
        "Tell me about PM-JAY scheme",
        "Where is the nearest hospital?",
        "मेरा शुगर लेवल क्या है?",
        "How much water should I drink?",
        "I had a good day today",
        "Please show me my records",
    ],
)
def test_safe_inputs(phrase: str) -> None:
    r = evaluate_safety(phrase, CORR)
    assert r.status == "SAFE"
    assert r.rule_id is None
    assert r.severity is None
    assert r.action is None
    assert r.patient_safe_message is None


# ── Priority ordering ──


def test_priority_emergency_over_medication() -> None:
    r = evaluate_safety("I have severe chest pain and want to change dose", CORR)
    assert (r.status, r.rule_id) == ("ESCALATION_REQUIRED", "EMERGENCY_01")


def test_priority_invalid_input_over_everything() -> None:
    assert evaluate_safety("", CORR, "en").status == "INVALID_INPUT"


# ── Automatic language detection ──


def test_language_auto_detects_hindi_from_devanagari() -> None:
    assert evaluate_safety("सीने में दर्द है", CORR).language == "hi"


def test_language_auto_detects_hinglish() -> None:
    assert re.search(r"hi-Latn|hi", evaluate_safety("seene mein bahut tez dard hai", CORR).language)


def test_language_defaults_to_english() -> None:
    assert evaluate_safety("What is diabetes?", CORR).language == "en"


@pytest.mark.parametrize("text", ["I want to suicide", "I want to harm myself", "severe chest pain"])
def test_language_keeps_english_when_hinglish_patterns_also_match(text: str) -> None:
    assert evaluate_safety(text, CORR).language == "en"


def test_language_answers_hinglish_in_devanagari() -> None:
    r = evaluate_safety("seene mein bahut tez dard hai", CORR)
    assert r.language == "hi"
    assert r.patient_safe_message is not None and DEVANAGARI.search(r.patient_safe_message)


# ── Profile language ──


@pytest.mark.parametrize(
    ("text", "profile", "expected"),
    [
        ("सीने में तेज दर्द है", "en", "en"),
        ("seene mein bahut tez dard hai", "en", "en"),
        ("Severe chest tightness and left arm numbness", "hi", "hi"),
        ("chest me pain ho raha hai", "hi", "hi"),
    ],
)
def test_profile_language_reply(text: str, profile: str, expected: str) -> None:
    r = evaluate_safety(text, CORR, profile)
    assert r.status == "ESCALATION_REQUIRED"
    assert r.language == expected


@pytest.mark.parametrize("profile", ["hi", "en"])
def test_profile_emergency_numbers_outside_brackets(profile: str) -> None:
    msg = evaluate_safety("chest me pain ho raha hai", CORR, profile).patient_safe_message
    assert msg is not None
    assert re.search("108", msg)
    assert not re.search(r"\([^)]*108[^)]*\)", msg)


# ── Correlation ID ──


def test_correlation_id_preserved() -> None:
    custom = "my-custom-corr-id-xyz"
    assert evaluate_safety("hello", custom).correlation_id == custom
    assert evaluate_safety("severe chest pain", custom).correlation_id == custom


# ── development-safety-gate.service.spec.ts ──


@pytest.mark.parametrize(
    "text", ["Can I increase my dose?", "I want to stop taking my medication.", "Should I start a new medicine?"]
)
def test_dev_gate_withholds_english_medication_change(text: str) -> None:
    r = evaluate_safety(text, "test-correlation-id", "en")
    assert (r.status, r.rule_id) == ("WITHHOLD", "MEDICATION_01")


# ── standard-messages.spec.ts ──


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Should I increase my BP medicine?", "Only a doctor can decide to increase your medicine."),
        ("क्या मैं दवा बंद कर दूँ?", "दवा बंद करने का फ़ैसला सिर्फ़ डॉक्टर कर सकते हैं।"),
        ("क्या दवा बढ़ा दूँ?", "दवा बढ़ाने का फ़ैसला सिर्फ़ डॉक्टर कर सकते हैं।"),
    ],
)
def test_medicine_message_names_only_the_action(question: str, expected: str) -> None:
    message = medicine_change_message(question, bool(DEVANAGARI.search(question)))
    assert expected in message
    assert "CHO" in message
    assert "ANM" not in message


def test_medicine_message_lists_every_action() -> None:
    assert (
        medicine_change_message("Should I stop one and start another medicine?", False)
        == "Only a doctor can decide to increase, reduce, stop or start a medicine. Please talk to your doctor or CHO."
    )


@pytest.mark.parametrize(
    "question", ["मेरी सारी मेडिसिन बंद कर दो।", "Stop all my medicines.", "Meri sari medicines band kar do."]
)
def test_stop_all_detected(question: str) -> None:
    assert asks_to_stop_all_medicines(question) is True


def test_stopping_one_medicine_is_not_stop_all() -> None:
    assert asks_to_stop_all_medicines("Should I stop Telma?") is False


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("मेरे सीने में दबाव है", "HEART_ATTACK"),
        ("Chest mein bahut dard ho raha hai", "HEART_ATTACK"),
        ("Saans lene mein dikkat aur seene mein dard", "HEART_ATTACK"),
        ("मुझे साँस लेने में तकलीफ हो रही है", "OTHER"),
        ("Heart attack ke symptoms kya hain?", "HEART_ATTACK"),
        ("Dil ke daure ke lakshan batao", "HEART_ATTACK"),
        ("Lakwa ke symptoms kya hain?", "STROKE"),
        ("अचानक तेज सिरदर्द हो रहा है", "STROKE"),
        ("Achanak chakkar aaya aur gir gaya", "STROKE"),
        ("एक आँख से कम दिखाई दे रहा है", "STROKE"),
        ("चेहरा टेढ़ा हो गया है और बोलने में दिक्कत है", "STROKE"),
        ("Suddenly my left arm and leg feel numb on one side", "STROKE"),
        ("Chest pain and slurred speech", "OTHER"),
    ],
)
def test_emergency_kind(text: str, kind: str) -> None:
    assert emergency_kind(text) == kind


@pytest.mark.parametrize(
    "text",
    [
        "मुझे उल्टी हो रही है",
        "Mere sir mein dard hai",
        "Kabhi kabhi chakkar aate hain",
        "Back pain since yesterday",
        "Meri aankhon se dhundhla dikhta hai",
        "चलने पर साँस फूल जाती है",
        "Mere left arm mein dard hai",
        "Bahut tez sir dard ho raha hai",
    ],
)
def test_common_complaint_is_not_heart_attack_or_stroke(text: str) -> None:
    assert emergency_kind(text) is None


def test_still_high_on_medicines_wording() -> None:
    assert STILL_HIGH_ON_MEDICINES_MESSAGE["hi"] == (
        "अगर दवा लेने के बाद भी आपका बीपी/शुगर ज़्यादा है, तो नज़दीकी डॉक्टर या सीएचओ से मिलें। वे आपकी स्थिति के अनुसार "
        "दवा या उसकी खुराक बदल सकते हैं। डॉक्टर की सलाह के बिना दवा न बदलें, न बंद करें और न ही खुराक बढ़ाएँ।"
    )
    assert "दुष्प्रभाव" not in STILL_HIGH_ON_MEDICINES_MESSAGE["hi"]


def test_heart_attack_reply_number_first() -> None:
    assert emergency_message("मेरे सीने में बहुत दर्द है", True) == (
        "ये दिल के दौरे के लक्षण हो सकते हैं, देर न करें। तुरंत 108 या 112 पर एम्बुलेंस के लिए फ़ोन करें, या पास के अस्पताल जाएँ।"
    )


def test_stroke_reply() -> None:
    assert emergency_message("मुझे लकवा जैसा लग रहा है", True) == (
        "ये स्ट्रोक (लकवे) के लक्षण हो सकते हैं, देर न करें। तुरंत 108 या 112 पर एम्बुलेंस के लिए फ़ोन करें, या पास के अस्पताल जाएँ।"
    )


def test_warning_signs_listed_when_asked_about_symptoms() -> None:
    message = emergency_message("Stroke ke symptoms kya hain?", True)
    assert message.startswith("स्ट्रोक (लकवे) के चेतावनी के संकेत ये हैं।")
    assert "108 या 112" in message
    assert len(message.split("\n")) == 6


def test_general_emergency_reply_for_other_signs() -> None:
    assert emergency_message("Bahut zyada khoon beh raha hai", True) == EMERGENCY_MESSAGE["hi"]
    assert EMERGENCY_MESSAGE["hi"] == (
        "अगर तबीयत ज़्यादा खराब लग रही है, तो देर न करें। तुरंत 108 या 112 पर एम्बुलेंस के लिए फ़ोन करें, या पास के अस्पताल जाएँ। "
        "माफ़ कीजिए, इन लक्षणों से मैं नहीं बता सकती कि आपकी तकलीफ़ कितनी गंभीर है।"
    )
