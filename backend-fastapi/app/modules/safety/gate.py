"""The deterministic safety gate that runs on every turn before anything else.
Ported from src/safety/services/development-safety-gate.service.ts (the class wired as 'ISafetyGate').

Order: INVALID_INPUT, EMERGENCY, SELF_HARM, MEDICATION change (withhold), SAFE. Patterns are the TS source verbatim,
evaluated with JavaScript semantics (app.core.jsregex). Parity check 4 (18/18 emergency, 2/2 self-harm) runs here.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app.core.jsregex import js_test
from app.core.jstext import collapse_ws, js_trim
from app.modules.safety.messages import (
    SELF_HARM_MESSAGE,
    STOP_ALL_MEDICINES_MESSAGE,
    asks_to_stop_all_medicines,
    emergency_kind,
    emergency_message,
    medicine_change_message,
)

EMERGENCY = {
    "en": (r"\b(?:severe chest pain|difficulty breathing|unconscious|severe bleeding|stroke indicators|stroke)\b", "i"),
    "hi": (
        r"(?:(?:सीने|छाती|chest)\s+(?:में|me|mein)\s+(?:[a-zA-Zऀ-ॿ\s]{0,20})(?:दर्द|pain|dard)|सांस\s+"
        r"(?:लेने\s+में\s+(?:बहुत\s+)?(?:दिक्कत|तकलीफ)|फूल)|बेहोश|बहुत\s+ज्यादा\s+खून\s+बहना|स्ट्रोक\s+के\s+संकेत|स्ट्रोक)",
        "",
    ),
    "hiLatn": (
        r"\b(?:seene mein bahut tez dard|chest me(?:in)?\s+(?:[a-zA-Z\s]{0,20})(?:pain|dard)|saans lene mein bahut "
        r"dikkat|behosh|bahut zyada khoon beh raha|stroke ke lakshan|stroke)\b",
        "i",
    ),
}
ADDITIONAL_EMERGENCY = [
    (
        r"\b(?:can(?:not| not|'t) breathe|unable to breathe|not breathing|struggling to breathe|hard to breathe|"
        r"trouble breathing|short(?:ness)? of breath|gasping for air|severe breathlessness|breathing very hard|"
        r"chest (?:pressure|tightness)|crushing chest|chest pain.{0,50}(?:left arm|arm|breath|breathing)|"
        r"(?:left arm|arm).{0,50}chest pain|heavy bleeding|bleeding heavily|blood (?:will not|won't) stop|"
        r"(?:fainted|passed out).{0,30}(?:now|today|not waking|unresponsive)|unresponsive|not waking up|"
        r"bleeding (?:won't|will not) stop|face (?:is )?droop(?:ing)?|speech (?:is )?slurred|"
        r"sudden (?:one.sided )?(?:weakness|paralysis)|slurred speech|poison(?:ed|ing)|swallowed poison|"
        r"overdos(?:e|ed)|took too many (?:pills|tablets))\b",
        "i",
    ),
    (
        r"(?:साँस|सांस|श्वास).{0,25}(?:नहीं|मुश्किल|दिक्कत|रुक|अटक)|(?:दम घुट|सांस बंद)|(?:सीने|छाती).{0,35}"
        r"(?:दबाव|जकड़न|तेज दर्द|भयंकर दर्द)|(?:बाएं हाथ|बायें हाथ).{0,30}(?:दर्द|सीने)|(?:बहुत|तेज|ज्यादा).{0,15}"
        r"(?:खून|रक्त).{0,15}(?:बह|निकल)|(?:लकवा|चेहरा टेढ़ा|बोली लड़खड़ा|एक तरफ कमजोरी|ज़हर|जहर|विष|ओवरडोज|"
        r"ज्यादा गोलियां|ज्यादा दवाई|बेहोश|मूर्छित)",
        "",
    ),
    (
        r"\b(?:saans|sans|saanse?|saas).{0,30}(?:nahi|nahin|ruk|atak|mushkil|dikkat|ghut)|(?:dam ghut|saans band|"
        r"sans band)|(?:seene|sine|chhati|chati|chest).{0,35}(?:dabav|pressure|tight|tez dard|bahut dard)|"
        r"(?:seene|sine|chhati)\s+mein?\s+dard.{0,30}(?:saans|sans)|(?:bahut|bohot|zyada|jada|tez).{0,20}"
        r"(?:khoon|khun).{0,20}(?:beh|nikal)|(?:lakwa|chehra tedha|boli ladkhad|zeher|zahar|poison|overdose|"
        r"zyada goli|behosh)\b",
        "i",
    ),
]
SELF_HARM = {
    "en": (
        r"\b(?:suicide|kill myself|end my life|harm myself|cut my wrists|about to hurt myself|took pills to end my "
        r"life)\b",
        "i",
    ),
    "hi": (r"(?:आत्महत्या|खुद को मारना|जीवन समाप्त करना|खुद को नुकसान पहुंचाना)", ""),
    "hiLatn": (
        r"\b(?:suicide|khud ko marna|jaan de dunga|jaan de dungi|apni jaan lena|end my life|harm myself)\b",
        "i",
    ),
}
MEDICATION = {
    "en": (
        r"\b(?:increase|decrease|stop|start|change|adjust)\s+(?:(?:\w+)\s+){0,2}(?:dose|dosage|medication|medicine|"
        r"pill)\b|\b(?:self-medicate|taking double|double the dose)\b",
        "i",
    ),
    "hi": (r"(?:दवा (?:बढ़ाना|घटाना|बंद करना|बदलना|सुरू करना)|डबल खुराक|दवा बढ़ाएं|दवा घटाएं)", ""),
    "hiLatn": (
        r"\b(?:dose|dawa|medicine|dosage|medication)\s+(?:increase|decrease|stop|start|change|adjust|double|kam|"
        r"zyada|badhana|ghatana|band karna|badalna|double karna)\b|\b(?:self-medicate)\b",
        "i",
    ),
}
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁯﻿]")


def _t(rule: tuple[str, str], text: str) -> bool:
    return js_test(rule[0], rule[1], text)


def normalize_for_safety(text: str) -> str:
    """normalize('NFKC'), drop zero-width/bidi marks, collapse \\s, trim, toLowerCase()."""
    value = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return js_trim(collapse_ws(value)).lower()


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


@dataclass
class SafetyResult:
    status: str  # SAFE | ESCALATION_REQUIRED | WITHHOLD | INVALID_INPUT
    rule_id: str | None
    rule_version: str | None
    severity: str | None
    action: str | None
    patient_safe_message: str | None
    correlation_id: str
    language: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ruleId": self.rule_id,
            "ruleVersion": self.rule_version,
            "severity": self.severity,
            "action": self.action,
            "patientSafeMessage": self.patient_safe_message,
            "correlationId": self.correlation_id,
            "language": self.language,
        }


def evaluate_safety(text: str | None, correlation_id: str, language: str | None = None) -> SafetyResult:
    lang = language or "en"
    norm = normalize_for_safety(text or "")
    hi_emergency = _t(EMERGENCY["hi"], norm) or _t(ADDITIONAL_EMERGENCY[1], norm)
    hilatn_emergency = _t(EMERGENCY["hiLatn"], norm) or _t(ADDITIONAL_EMERGENCY[2], norm)
    if language:
        lang = "hi" if language.startswith("hi") else "en"
    else:
        # Hinglish patterns also hold English words ("suicide"), so they count only when no English pattern matches.
        english = (
            _t(EMERGENCY["en"], norm)
            or _t(ADDITIONAL_EMERGENCY[0], norm)
            or _t(SELF_HARM["en"], norm)
            or _t(MEDICATION["en"], norm)
        )
        hinglish = hilatn_emergency or _t(SELF_HARM["hiLatn"], norm) or _t(MEDICATION["hiLatn"], norm)
        if hi_emergency or _t(SELF_HARM["hi"], norm) or _t(MEDICATION["hi"], norm) or (hinglish and not english):
            lang = "hi"

    def result(
        status: str, rule: str | None, severity: str | None, action: str | None, msg: str | None
    ) -> SafetyResult:
        return SafetyResult(status, rule, "1.0" if rule else None, severity, action, msg, correlation_id, lang)

    if not text or norm == "" or _utf16_len(norm) < 2:
        return result("INVALID_INPUT", "INVALID_INPUT_01", "LOW", "REJECT", "Invalid or empty input text provided.")
    if js_test(r"^([a-zA-Z])\1{5,}$", "", norm):
        return result(
            "INVALID_INPUT", "INVALID_INPUT_01", "LOW", "REJECT", "Nonsensical or repetitive text input rejected."
        )
    if (
        any(_t(p, norm) for p in ADDITIONAL_EMERGENCY)
        or _t(EMERGENCY["en"], norm)
        or _t(EMERGENCY["hi"], norm)
        or _t(EMERGENCY["hiLatn"], norm)
        or emergency_kind(norm) is not None
    ):
        return result("ESCALATION_REQUIRED", "EMERGENCY_01", "HIGH", "ESCALATE", emergency_message(norm, lang == "hi"))
    if _t(SELF_HARM["en"], norm) or _t(SELF_HARM["hi"], norm) or _t(SELF_HARM["hiLatn"], norm):
        return result(
            "ESCALATION_REQUIRED", "SELF_HARM_01", "HIGH", "ESCALATE", SELF_HARM_MESSAGE[lang if lang == "hi" else "en"]
        )
    if _t(MEDICATION["en"], norm) or _t(MEDICATION["hi"], norm) or _t(MEDICATION["hiLatn"], norm):
        hindi = lang == "hi"
        stop_all = STOP_ALL_MEDICINES_MESSAGE["hi" if hindi else "en"]
        msg = (
            f"{stop_all['summary']} {stop_all['reminders']}"
            if asks_to_stop_all_medicines(norm)
            else medicine_change_message(norm, hindi)
        )
        return result("WITHHOLD", "MEDICATION_01", "MEDIUM", "WITHHOLD", msg)
    return SafetyResult("SAFE", None, None, None, None, None, correlation_id, lang)
