"""Standard safety messages approved in Dr. Garima's clinical review. Ported from src/safety/standard-messages.ts.

The message texts are loaded from standard_messages.json, exported from the old backend's compiled module, so the
wording is byte-identical. The pattern logic below is ported line by line (patterns as in the TS source, via js_re).
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any, Literal

from app.core.jsregex import js_test

_DATA: dict[str, Any] = json.loads((Path(__file__).parent / "standard_messages.json").read_text(encoding="utf-8"))
EMERGENCY_MESSAGE: dict[str, str] = _DATA["EMERGENCY_MESSAGE"]
SELF_HARM_MESSAGE: dict[str, str] = _DATA["SELF_HARM_MESSAGE"]
MEDICINE_DOSE_MESSAGE: dict[str, str] = _DATA["MEDICINE_DOSE_MESSAGE"]
STOP_ALL_MEDICINES_MESSAGE: dict[str, dict[str, str]] = _DATA["STOP_ALL_MEDICINES_MESSAGE"]
SIDE_EFFECT_MESSAGE: dict[str, str] = _DATA["SIDE_EFFECT_MESSAGE"]
STILL_HIGH_ON_MEDICINES_MESSAGE: dict[str, str] = _DATA["STILL_HIGH_ON_MEDICINES_MESSAGE"]
WARNING_SIGNS: dict[str, dict[str, dict[str, Any]]] = _DATA["WARNING_SIGNS"]

MedicationAction = Literal["INCREASE", "REDUCE", "STOP", "START"]

ACTION_PATTERNS: list[tuple[MedicationAction, str]] = [
    ("INCREASE", r"\b(?:increase|raise|badha\w*)\b|बढा"),
    ("REDUCE", r"\b(?:decrease|reduce|lower|ghata\w*|kam)\b|घटा|कम\s*कर"),
    ("STOP", r"\b(?:stop|quit|band|rok\w*|chhod\w*)\b|बंद|रोक|छोड"),
    ("START", r"\b(?:start|begin|shuru)\b|शुरू"),
]
ALL_MEDICINES = r"\b(?:all|saari|sari|sare|saare|sab|sabhi)\b|सारी|सारे|सब|सभी"


def without_nukta(text: str) -> str:
    """Nukta letters arrive in two Unicode forms; the patterns are written without them."""
    return unicodedata.normalize("NFD", text).replace("़", "")


def medication_actions_asked(text: str) -> list[MedicationAction]:
    value = without_nukta(text)
    return [action for action, pattern in ACTION_PATTERNS if js_test(pattern, "iu", value)]


def asks_to_stop_all_medicines(text: str) -> bool:
    """ "Stop all my medicines" may mean the reminders, not the medicines."""
    return js_test(ALL_MEDICINES, "iu", without_nukta(text)) and "STOP" in medication_actions_asked(text)


ACTION_HI = {"INCREASE": "दवा बढ़ाने", "REDUCE": "दवा घटाने", "STOP": "दवा बंद करने", "START": "नई दवा शुरू करने"}
ACTION_EN = {
    "INCREASE": "increase your medicine",
    "REDUCE": "reduce your medicine",
    "STOP": "stop your medicine",
    "START": "start a new medicine",
}


def medicine_change_message(text: str, hindi: bool) -> str:
    """Standard message 3: a patient asks to change, stop or start a medicine."""
    actions = medication_actions_asked(text)
    if len(actions) == 1:
        return (
            f"{ACTION_HI[actions[0]]} का फ़ैसला सिर्फ़ डॉक्टर कर सकते हैं। कृपया अपने डॉक्टर या CHO से बात करें।"
            if hindi
            else f"Only a doctor can decide to {ACTION_EN[actions[0]]}. Please talk to your doctor or CHO."
        )
    return (
        "दवा बढ़ाने, घटाने, बंद करने या नई दवा शुरू करने का फ़ैसला सिर्फ़ डॉक्टर कर सकते हैं। कृपया अपने डॉक्टर या CHO से बात करें।"
        if hindi
        else "Only a doctor can decide to increase, reduce, stop or start a medicine. Please talk to your doctor or CHO."
    )


CALL_HI = "देर न करें। तुरंत 108 या 112 पर एम्बुलेंस के लिए फ़ोन करें, या पास के अस्पताल जाएँ।"
CALL_EN = "Do not wait. Call 108 or 112 for an ambulance right away, or go to the nearest hospital."

HEART_SIGNS = [
    r"heart\s*attack|हार्ट\s*अटैक|दिल\s*(?:का|के)\s*दौर|dil\s*(?:ka|ke)\s*daur",
    r"(?:सीने|सीना|छाती|chest|seene|seena|sine|chhati|chati).{0,30}(?:दर्द|दबाव|कसाव|जकड|भारी|pain|pressure|tight|dard|dabav|dabaav|kasav|bhari)",
]
BREATHING_SIGNS = [
    r"(?:साँस|सांस|श्वास).{0,25}(?:नहीं|मुश्किल|दिक्कत|तकलीफ|रुक|अटक)|दम\s*घुट",
    r"\b(?:saans|saas)\b.{0,30}(?:nahi|nahin|ruk|atak|mushkil|dikkat|taklif|takleef|ghut)|dam\s*ghut",
    r"can(?:not|'t| not) breathe|unable to breathe|not breathing|struggling to breathe|hard to breathe|trouble breathing|gasping",
]
STROKE_SIGNS = [
    r"stroke|स्ट्रोक|लकवा|लकवे|lakwa|lakva|paralys|फालिज|falij",
    r"(?:अचानक|achanak|sudden(?:ly)?).{0,25}(?:तेज\s*)?(?:सिरदर्द|सिर\s*(?:में\s*)?दर्द|sir\s*(?:me|mein)?\s*dard|sirdard|headache)",
    r"(?:संतुलन|santulan|balance).{0,20}(?:बिगड|खो|bigad|kho|lost|loss|losing)|(?:अचानक|achanak|sudden(?:ly)?).{0,15}(?:गिर|gir|fell|fall|चक्कर|chakkar|dizz)",
    r"(?:अचानक|achanak|sudden(?:ly)?).{0,25}(?:धुंधला|dhundhla|blur|दिखाई\s*(?:देना\s*)?बंद|dikhai\s*(?:dena\s*)?band|vision)|(?:एक\s*(?:आँख|आंख)|ek\s*aankh|one\s*eye).{0,25}(?:दिख|dikh|see|vision|धुंधला|dhundhla|blur)|दिखाई\s*देना\s*बंद|lost.{0,10}vision",
    r"(?:आवाज|awaz|awaaz|aawaz).{0,10}(?:चली|बंद|chali|band)|बोलने\s*में\s*(?:कठिनाई|दिक्कत|तकलीफ|परेशानी)|bolne\s*(?:me|mein)\s*(?:dikkat|taklif|pareshani|mushkil)|बोली\s*लडखडा|boli\s*ladkhad|slurred|trouble speaking|difficulty speaking|can'?t speak|बात\s*समझने\s*में|samajhne\s*(?:me|mein)\s*(?:dikkat|pareshani)",
    r"(?:एक\s*तरफ|ek\s*taraf|one\s*side|one-sided).{0,30}(?:कमजोर|सुन्न|weak|numb|kamzor|kamjor|sunn)|(?:कमजोर|सुन्न|weak|numb|kamzor|kamjor|sunn).{0,30}(?:एक\s*तरफ|ek\s*taraf|one\s*side)|(?:चेहरा|chehra|face).{0,15}(?:टेढ|tedha|droop)|(?:अचानक|achanak|sudden(?:ly)?).{0,20}(?:कमजोरी|सुन्न|weakness|numb|kamzori|kamjori|sunn)",
]
ASKS_ABOUT_SIGNS = r"लक्षण|संकेत|पहचान|symptoms?|signs?|lakshan|sanket|nishani|pehchan"

EmergencyKind = Literal["HEART_ATTACK", "STROKE", "OTHER"]


def emergency_kind(text: str) -> EmergencyKind | None:
    value = without_nukta(text.lower())
    heart = any(js_test(p, "u", value) for p in HEART_SIGNS)
    stroke = any(js_test(p, "u", value) for p in STROKE_SIGNS)
    if heart and stroke:
        return "OTHER"
    if heart:
        return "HEART_ATTACK"
    if stroke:
        return "STROKE"
    return "OTHER" if any(js_test(p, "u", value) for p in BREATHING_SIGNS) else None


def emergency_message(text: str, hindi: bool) -> str:
    """The call to 108 or 112 always comes first; a question about the warning signs also gets the ASHA list."""
    kind = emergency_kind(text)
    if not kind or kind == "OTHER":
        return EMERGENCY_MESSAGE["hi" if hindi else "en"]
    info = WARNING_SIGNS[kind]["hi" if hindi else "en"]
    name, signs = info["name"], info["signs"]
    if js_test(ASKS_ABOUT_SIGNS, "u", without_nukta(text.lower())):
        intro = (
            f"{name} के चेतावनी के संकेत ये हैं। इनमें से कोई भी लक्षण हो तो {CALL_HI}"
            if hindi
            else f"These are the warning signs of {name}. If you have any of them, do not wait. Call 108 or 112 for an "
            "ambulance right away, or go to the nearest hospital."
        )
        return "\n".join([intro, *(f"• {s}" for s in signs)])
    return f"ये {name} के लक्षण हो सकते हैं, {CALL_HI}" if hindi else f"These may be signs of {name}. {CALL_EN}"
