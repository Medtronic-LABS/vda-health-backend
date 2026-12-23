"""Module-level constants and pure helpers of src/ai/orchestration/ai-orchestrator.service.ts (lines 100-495).

Exported patient-facing texts come from orchestrator_constants.json (exported from the old compiled module, byte-
identical). Patterns are the TS source verbatim, evaluated with JavaScript semantics (app.core.jsregex).
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any

from app.core.jsregex import js_re, js_test

_C: dict[str, Any] = json.loads((Path(__file__).parent / "orchestrator_constants.json").read_text(encoding="utf-8"))
NO_RELIABLE_ANSWER_HI: str = _C["NO_RELIABLE_ANSWER_HI"]
NO_RELIABLE_ANSWER_EN: str = _C["NO_RELIABLE_ANSWER_EN"]
CLINICAL_ADVICE_MESSAGE: dict[str, str] = _C["CLINICAL_ADVICE_MESSAGE"]
AYUSHMAN_ONLINE_PORTAL: str = _C["AYUSHMAN_ONLINE_PORTAL"]
AYUSHMAN_ONLINE_SECTION: dict[str, dict[str, str]] = _C["AYUSHMAN_ONLINE_SECTION"]
VAY_VANDANA_VIDEO: dict[str, dict[str, str]] = _C["VAY_VANDANA_VIDEO"]
VAY_VANDANA_IN_PERSON_ANSWER: dict[str, dict[str, Any]] = _C["VAY_VANDANA_IN_PERSON_ANSWER"]
AYUSHMAN_IN_PERSON_ANSWER: dict[str, dict[str, Any]] = _C["AYUSHMAN_IN_PERSON_ANSWER"]

# Terminology found in the indexed IPHS 2022 documents; retrieval only. (service pattern, flags), query, evidence.
IPHS_SERVICE_SEARCH_TERMS: list[dict[str, Any]] = [
    {
        "service": (r"^(?:ultrasound|usg|sonography)$", "i"),
        "query": "IPHS 2022 Ultrasound USG sonography diagnostic facility Community Health Centre District Hospital",
        "evidenceTerms": ["Ultrasound", "USG", "sonography"],
    },
    {
        "service": (r"^X-ray$", "i"),
        "query": "IPHS 2022 X-ray radiography diagnostic facility",
        "evidenceTerms": ["X-ray", "X ray", "Xray", "radiography"],
    },
    {
        "service": (r"^MRI$", "i"),
        "query": "IPHS 2022 Magnetic Resonance Imaging MRI diagnostic facility",
        "evidenceTerms": ["Magnetic Resonance Imaging", "MRI"],
    },
    {"service": (r"^ecg$", "i"), "query": "Electrocardiography ECG", "evidenceTerms": ["Electrocardiography", "ECG"]},
    {
        "service": (r"^hba1c$", "i"),
        "query": "HbA1c glycosylated haemoglobin",
        "evidenceTerms": ["HbA1c", "glycosylated haemoglobin", "glycosylated hemoglobin"],
    },
    {
        "service": (r"^blood glucose$", "i"),
        "query": "blood glucose blood sugar",
        "evidenceTerms": ["blood glucose", "blood sugar"],
    },
    {
        "service": (r"^cbc$", "i"),
        "query": "CBC complete blood count Hematology",
        "evidenceTerms": ["CBC", "complete blood count"],
    },
]

GOVERNMENT_LIST_LIMIT = 10  # government facilities listed in one reply; the facilities tab has the rest

SERVICE_NAMES_HI: dict[str, str] = {
    "medicine": "दवाइयों",
    "medicines": "दवाइयों",
    "test": "जाँच",
    "tests": "जाँच",
    "lab test": "जाँच",
    "lab tests": "जाँच",
    "dialysis": "डायलिसिस",
    "x-ray": "एक्स-रे",
    "xray": "एक्स-रे",
    "ultrasound": "अल्ट्रासाउंड",
    "delivery": "डिलीवरी",
    "vaccination": "टीकाकरण",
    "surgery": "ऑपरेशन",
}


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def basic_education_topic(input_text: str, patient_age: Any) -> str | None:
    """Narrow education route ('FEVER' | 'HBA1C'); applied only after safety and identity checks."""
    if (
        _utf16_len(input_text) > 75
        or js_test(
            r"\b(?:report|result|value|reading|dose|medicine|tablet|pill|prescription)\b|रिपोर्ट|नतीजा|मान|खुराक|दवा|गोली|पर्ची",
            "u",
            input_text,
        )
        or js_test(r"\d", "u", js_re(r"\b(?:hba1c|a1c)\b", "giu").sub("", input_text))
    ):
        return None
    age = _js_number(patient_age)
    if (
        age >= 18
        and js_test(r"\b(?:fever|bukhar)\b|बुखार", "u", input_text)
        and not js_test(
            r"\b(?:headache|cough|vomit|rash|pain|breath|pregnan|child)\b|सिरदर्द|सिर\s*दर्द|खांसी|खाँसी|उल्टी|दर्द|सांस|साँस|गर्भ",
            "u",
            input_text,
        )
        and js_test(
            r"\b(?:what should i do|what can i do|self care|kya karu|kya karun)\b|क्या\s*(?:करूं|करूँ|करना|करें)",
            "iu",
            input_text,
        )
    ):
        return "FEVER"
    if (
        js_test(r"\b(?:hba1c|a1c)\b|एच\s*बी\s*ए\s*वन\s*सी", "iu", input_text)
        and not js_test(r"\b(?:my|mine|meri|mera|mujhe|i have)\b|मेरी|मेरा|मुझे", "u", input_text)
        and js_test(r"\b(?:what|mean|meaning|explain|kya|hota|hai)\b|क्या|होता|समझा", "u", input_text)
    ):
        return "HBA1C"
    return None


def _js_number(value: Any) -> float:
    """Number(value) for the values a patient age can hold (number, numeric string, null/undefined)."""
    if value is None:  # null -> 0 (undefined -> NaN); both fail ">= 18"
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return 0.0
        try:
            return float(text)
        except ValueError:
            return float("nan")
    return float("nan")


def clinical_question_kind(text: str) -> str:
    """Picks the deflection for a clinical question: SIDE_EFFECT | STILL_HIGH | DOSE | MEDICINE | GENERAL."""
    if js_test(r"\b(?:side\s*effects?|reaction|dushprabhav)\b|साइड\s*इफेक्ट|दुष्प्रभाव|रिएक्शन", "iu", text):
        return "SIDE_EFFECT"
    if js_test(
        r"(?:despite|even after|still|बावजूद|के\s*बाद\s*भी|पर\s*भी|फिर\s*भी|ke\s*baad\s*bhi|par\s*bhi|phir\s*bhi).{0,40}"
        r"(?:high|zyada|jyada|ज़्यादा|ज्यादा|बढ़|बढ|badh)|(?:high|zyada|jyada|ज़्यादा|ज्यादा|बढ़|बढ|badh).{0,40}"
        r"(?:despite|even after|बावजूद|के\s*बाद\s*भी|पर\s*भी|फिर\s*भी|ke\s*baad\s*bhi|par\s*bhi|phir\s*bhi)",
        "iu",
        text,
    ):
        return "STILL_HIGH"
    if js_test(r"\b(?:dose|dosage|double|missed?|skip(?:ped)?|bhool|bhul)\b|खुराक|दोगुनी|छूट|भूल", "iu", text):
        return "DOSE"
    return (
        "MEDICINE"
        if js_test(r"\b(?:medicines?|medications?|tablets?|pills?|dawai|dawa|goli)\b|दवा|दवाई|गोली|मेडिसिन", "iu", text)
        else "GENERAL"
    )


def _devanagari_word(pattern: str) -> str:
    return rf"(?<![ऀ-ॿ])(?:{pattern})(?![ऀ-ॿ])"


DEVANAGARI_MEDICINE_WORDING: list[tuple[str, str]] = [
    (_devanagari_word("मेडिसिन(?:्स|ें)?|मेडिसिंस|मेडिकेशन(?:्स)?"), "दवाई"),
    (_devanagari_word("टेबलेट(?:्स)?|टैबलेट्स"), "टैबलेट"),
    (_devanagari_word("पेंडिंग"), "बाकी"),
    (_devanagari_word("मिस(?:्ड)?"), "छूट"),
    (_devanagari_word("शेड्यूल|टाइमिंग|टाइम"), "समय"),
    (_devanagari_word("डोज़?"), "खुराक"),
]


def apply_devanagari_medicine_wording(text: str) -> str:
    for pattern, replacement in DEVANAGARI_MEDICINE_WORDING:
        text = js_re(pattern, "gu").sub(replacement, text)
    return text


SPOKEN_NUMBERS: dict[str, str] = {
    "five": "5", "ten": "10", "twenty": "20", "forty": "40", "fifty": "50", "eighty": "80", "hundred": "×100",
    "thousand": "×1000", "फाइव": "5", "पांच": "5", "पाँच": "5", "टेन": "10", "दस": "10", "ट्वेंटी": "20", "बीस": "20",
    "फोर्टी": "40", "फ़ोर्टी": "40", "चालीस": "40", "फिफ्टी": "50", "पचास": "50", "एटी": "80", "अस्सी": "80",
    "हंड्रेड": "×100", "सौ": "×100", "थाउजेंड": "×1000", "हज़ार": "×1000", "हजार": "×1000",
}  # fmt: skip

DEVANAGARI_SOUNDS: dict[str, str] = {
    "क": "k", "ख": "k", "ग": "g", "घ": "g", "च": "c", "छ": "c", "ज": "j", "झ": "j", "ट": "t", "ठ": "t", "ड": "d",
    "ढ": "d", "ण": "n", "त": "t", "थ": "t", "द": "d", "ध": "d", "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "b",
    "म": "m", "र": "r", "ल": "l", "व": "v", "श": "s", "ष": "s", "स": "s", "ं": "n",
}  # fmt: skip


def _code_points(text: str) -> list[str]:
    """[...string] iterates code points (a Python str already does)."""
    return list(text)


def medicine_word_key(word: str) -> str:
    """Consonant skeleton comparing a spoken or misspelt medicine word with its verified name across scripts."""
    lower = unicodedata.normalize("NFC", word).lower()
    if js_test(r"[ऀ-ॿ]", "u", lower):
        replaced = js_re(r"[डढ]़", "gu").sub("r", js_re(r"फ़", "gu").sub("f", js_re(r"ज़", "gu").sub("z", lower)))
        skeleton = "".join(
            ch if js_test(r"[a-z]", "", ch) else DEVANAGARI_SOUNDS.get(ch, "") for ch in _code_points(replaced)
        )
    else:
        s = lower.replace("ph", "f").replace("sh", "s").replace("ch", "C").replace("ck", "k")
        s = js_re(r"c(?=[eiy])", "g").sub("s", s)
        s = s.replace("c", "k").replace("C", "c").replace("q", "k").replace("x", "ks").replace("w", "v")
        skeleton = js_re(r"[^a-z]|[aeiouyh]", "g").sub("", s)
    collapsed = js_re(r"(.)\1+", "g").sub(lambda m: m.group(1), skeleton)
    return collapsed if _utf16_len(collapsed) >= 3 else f"={lower}"


def medicine_question_keys(value: str) -> list[str]:
    """Word keys for medicine matching; spoken strengths become digits."""
    words = js_re(r"[\p{L}\p{M}\p{N}]+", "gu").findall(value.lower())
    keys: list[str] = []
    for word in words:
        spoken = SPOKEN_NUMBERS.get(word)
        previous = keys[-1] if keys else None
        if spoken and spoken.startswith("×"):
            factor = int(spoken[1:])
            if previous and js_test(r"^\d+$", "", previous):
                keys[-1] = str(int(previous) * factor)
            else:
                keys.append(str(factor))
        elif spoken:
            keys.append(spoken)
        else:
            keys.append(word if js_test(r"^\d+(?:\.\d+)?$", "", word) else medicine_word_key(word))
    return keys
