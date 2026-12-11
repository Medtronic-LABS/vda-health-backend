"""Fixed answers approved in Dr. Garima's clinical review. Ported from src/ai/orchestration/approved-answers.ts.

Answer texts are loaded from approved_answers.json, exported from the old backend's compiled module (byte-identical
wording). Topic detection and the BMI answer are ported line by line; patterns are the TS source verbatim.
"""

from __future__ import annotations

import json
import math
import unicodedata
from pathlib import Path
from typing import Any

from app.core.jsjson import _js_number
from app.core.jsregex import js_re, js_test

_DATA: dict[str, Any] = json.loads((Path(__file__).parent / "approved_answers.json").read_text(encoding="utf-8"))
APPROVED_ANSWERS: dict[str, dict[str, dict[str, Any]]] = _DATA["APPROVED_ANSWERS"]
FREE_DIALYSIS: dict[str, str] = _DATA["FREE_DIALYSIS"]
FARIDABAD_DIALYSIS: dict[str, str] = _DATA["FARIDABAD_DIALYSIS"]
JAN_AUSHADHI_FINDER: str = _DATA["JAN_AUSHADHI_FINDER"]
DIALYSIS_QUESTION = (r"\bdialysis\b|डायलिसिस", "iu")

BP = r"\b(?:bp|blood\s*pressure|hypertension)\b|बीपी|ब्लड\s*प्रेशर|रक्तचाप"
SUGAR = r"\b(?:diabetes|diabetic|sugar|madhumeh)\b|डायबिटीज|डायबिटिक|शुगर|मधुमेह"
DIET = r"\b(?:diet|food|foods|eat|eating|khana|khane|khaana|khau|khaun|bhojan|aahar)\b|डाइट|खाना|खाने|खाऊ|खाऊँ|खाऊं|भोजन|आहार|खान-पान"
LOW_SUGAR = r"(?:\bsugar\b|शुगर|glucose|ग्लूकोज).{0,20}(?:\bkam\b|\blow\b|\bgir|\bghat|\bdown\b|कम|गिर|घट)|(?:\blow\b|\bkam\b|कम)\s*(?:blood\s*)?(?:sugar|शुगर)"
SIGNS = r"\b(?:symptoms?|signs?|lakshan|nishani|pehchan|kaise\s*pata)\b|लक्षण|संकेत|पहचान|कैसे\s*पता"
WEIGHT = r"\b(?:wajan|vajan|wazan|vazan|weight|motapa|motapan|obesity|overweight|mota|moti|bmi)\b|वजन|मोटापा|मोटापे|मोटा|मोटी|बीएमआई"
WEIGHT_NORMAL = r"\b(?:normal|samanya|sahi|theek|thik|ideal|healthy|kitna|bmi)\b|सामान्य|सही|ठीक|कितना|नॉर्मल|बीएमआई"
WEIGHT_MORE = r"\b(?:jyada|zyada|jada|jyaada|zyaada|adhik|overweight|heavy|too\s*much|more)\b|ज्यादा|अधिक"
WEIGHT_RISK = r"\b(?:harm|harms|risk|risks|problems?|diseases?|nuksan|nuksaan|khatra|bimari|bimariyan)\b|नुकसान|खतरा|हानि|बीमारी|बीमारियां|बीमारियाँ"
FREE_OR_CHEAP = r"\b(?:free|low\s*cost|cheap|cheaper|affordable|muft|mufat|sasti|saste|sasta|kam\s*(?:daam|kharch\w*|paise))\b|मुफ्त|मुफ्त|फ्री|फ्री|सस्ती|सस्ते|सस्ता|कम\s*(?:दाम|खर्च|पैसे)"
MEDICINE_WORD = r"\b(?:medicines?|medications?|dawai|dawa|dava|tablets?|goli)\b|दवा|दवाई|दवाइयाँ|दवाइयां|गोली|मेडिसिन|जन\s*औषधि|jan\s*aushadhi|generic|जेनेरिक"


def _t(pattern: str, text: str) -> bool:
    return js_test(pattern, "iu", text)


def _no_nukta(text: str) -> str:
    return unicodedata.normalize("NFD", text).replace("़", "")


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def approved_answer_topic(text: str) -> str | None:
    """Picks an approved topic for a general question; reports, readings and prescriptions keep their own routes."""
    value = _no_nukta(text)
    if _utf16_len(value) > 120 or _t(r"\b(?:report|result|reading|prescription)\b|रिपोर्ट|नतीजा|पर्ची", value):
        return None
    if (_t(LOW_SUGAR, value) or _t(r"hypoglyc|हाइपो", value)) and not _t(
        r"(?:कम|kam)\s*(?:कर|kar)|\blower\b|\breduce\b", value
    ):
        return "LOW_SUGAR"
    if (
        _t(WEIGHT, value)
        and (_t(WEIGHT_NORMAL, value) or (_t(WEIGHT_MORE, value) and not _t(WEIGHT_RISK, value)))
        and not _t(r"(?:कम|kam|घटा|ghata)\s*(?:कर|kar)|\b(?:reduce|lose|lower)\b", value)
    ):
        return "WEIGHT_CHECK"
    if js_test(r"\d", "u", value):
        return None
    scheme_question = _t(r"ayushman|pm[\s-]*jay|golden\s*card|आयुष्मान|पीएम[\s-]*जे|गोल्डन\s*कार्ड", value)
    if (
        not scheme_question
        and (_t(FREE_OR_CHEAP, value) or _t(r"jan\s*aushadhi|जन\s*औषधि", value))
        and _t(MEDICINE_WORD, value)
    ):
        return "FREE_MEDICINES"
    if (
        not scheme_question
        and _t(FREE_OR_CHEAP, value)
        and _t(r"\b(?:tests?|janch|jaanch|dialysis)\b|जाँच|जांच|टेस्ट|डायलिसिस", value)
    ):
        return "FREE_TESTS"
    if _t(MEDICINE_WORD, value):
        return None
    if _t(SUGAR, value) and _t(SIGNS, value):
        return "DIABETES_SIGNS"
    if _t(WEIGHT, value) and _t(WEIGHT_RISK, value):
        return "WEIGHT_RISKS"
    if _t(
        r"\b(?:tobacco|smoking|smoke|cigarettes?|bidi|beedi|gutkha|khaini)\b|टोबैको|तंबाकू|तम्बाकू|स्मोकिंग|धूम्रपान|बीडी|सिगरेट|गुटखा|खैनी",
        value,
    ) and _t(
        r"\b(?:harm|harms|harmful|damage|bad|effects?|nuksan|nuksaan|risk)\b|नुकसान|नुकसान|खतरा|खतरा|असर|हानि", value
    ):
        return "TOBACCO"
    if _t(
        r"\b(?:exercise|exercising|workout|physical\s*activity|vyayam|kasrat)\b|एक्सरसाइज|एक्सरसाइज|व्यायाम|कसरत|शारीरिक\s*गतिविधि",
        value,
    ) and _t(
        r"\b(?:why|important|benefits?|good|zaroori|jaruri|zaruri|kyu|kyon|kyun|fayda|faayda)\b|क्यों|जरूरी|जरूरी|फायदा|फायदा|लाभ",
        value,
    ):
        return "EXERCISE"
    if _t(SUGAR, value) and _t(
        r"\b(?:prevent|prevention|avoid|bachav|bachaav|bachne|bache|bachu)\b|बचाव|बचने|बचें|बचूं|बचूँ|रोकथाम", value
    ):
        return "DIABETES_PREVENTION"
    if _t(SUGAR, value) and _t(DIET, value):
        return "DIABETES_DIET"
    if _t(BP, value) and _t(r"\b(?:control|controlled|manage|lower|reduce|kam)\b|कंट्रोल|नियंत्रित|नियंत्रण|कम\s*कर", value):
        return "BP_CONTROL"
    if (
        not _t(BP, value)
        and _t(r"\b(?:diet|healthy\s*food|balanced\s*food)\b|डाइट|आहार", value)
        and _t(r"\b(?:what|kya|which)\b|क्या", value)
    ):
        return "HEALTHY_DIET"
    return None


BMI_BANDS = [
    (18.5, "कम वज़न की", "underweight"),
    (23.0, "सामान्य", "normal"),
    (25.0, "ज़्यादा वज़न की", "overweight"),
    (math.inf, "मोटापे की", "obesity"),
]


def _height_cm(value: str) -> float | None:
    cm = js_re(r"(\d{2,3}(?:\.\d)?)\s*(?:cm|सेमी|सेंटीमीटर|centimet(?:er|re)s?)", "iu").search(value)
    if cm:
        return float(cm.group(1))
    m = js_re(r"(\d\.\d{1,2})\s*(?:m|meters?|metres?|मीटर)(?![a-z])", "iu").search(value)
    if m:
        return float(m.group(1)) * 100
    ft = js_re(r"""(\d)\s*(?:feet|foot|ft|फुट|फीट|')\s*(?:(\d{1,2})\s*(?:inch(?:es)?|in|इंच|")?)?""", "iu").search(value)
    return (float(ft.group(1)) * 12 + float(ft.group(2) or 0)) * 2.54 if ft else None


def bmi_answer(text: str) -> dict[str, dict[str, Any]] | None:
    """ "Is my weight normal?" with a height and a weight: the BMI and its category (Asian cut-offs)."""
    value = _no_nukta(text)
    kg = js_re(r"(\d{2,3}(?:\.\d)?)\s*(?:kgs?|kilo(?:gram)?s?|किलो(?:ग्राम)?|किग्रा)", "iu").search(value)
    cm = _height_cm(value)
    if not kg or not cm:
        return None
    weight = float(kg.group(1))
    if cm < 100 or cm > 220 or weight < 20 or weight > 250:
        return None
    bmi = math.floor((weight / (cm / 100) ** 2) * 10 + 0.5) / 10  # Math.round(x * 10) / 10
    _, band_hi, band_en = next(b for b in BMI_BANDS if bmi < b[0])
    if band_en == "underweight":
        advice = {
            "hi": "पोषण और वज़न के बारे में नज़दीकी डॉक्टर या CHO से सलाह लें।",
            "en": "Ask your nearest doctor or CHO for advice on food and weight.",
        }
    elif band_en == "normal":
        advice = {
            "hi": "संतुलित खाना और रोज़ कम से कम 30 मिनट व्यायाम जारी रखें।",
            "en": "Keep eating a balanced diet and exercising for at least 30 minutes every day.",
        }
    else:
        advice = {
            "hi": "तला हुआ, मीठा और चिकनाई कम खाएँ, रोज़ कम से कम 30 मिनट व्यायाम करें, और नज़दीकी डॉक्टर या CHO से सलाह लें।",
            "en": "Eat less fried, sweet and fatty food, exercise for at least 30 minutes every day, and ask your "
            "nearest doctor or CHO for advice.",
        }
    shown = _js_number(bmi)
    return {
        "hi": {
            "summary": f"आपका बीएमआई लगभग {shown} है। सरकारी मानकों के अनुसार यह {band_hi} श्रेणी में आता है।",
            "bullets": [
                "बीएमआई 18.5 से कम: कम वज़न। 18.5 से 22.9: सामान्य। 23 से 24.9: ज़्यादा वज़न। 25 या ज़्यादा: मोटापा।",
                advice["hi"],
                "कमर का नाप भी देखें: पुरुषों में 90 और महिलाओं में 80 सेंटीमीटर से ज़्यादा न हो।",
            ],
        },
        "en": {
            "summary": f"Your BMI is about {shown}. By government standards, this is in the {band_en} range.",
            "bullets": [
                "BMI below 18.5: underweight. 18.5 to 22.9: normal. 23 to 24.9: overweight. 25 or more: obesity.",
                advice["en"],
                "Also check your waist: it should not be over 90 centimetres in men or 80 centimetres in women.",
            ],
        },
    }
