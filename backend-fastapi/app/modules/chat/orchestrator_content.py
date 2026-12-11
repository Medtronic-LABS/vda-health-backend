"""Content builders and prescription-context resolution from AiOrchestratorService (TS lines 539-1167).

Each function is the private method of the same name, ported line by line. Patient texts are verbatim; differential
tests against the old compiled class pin them (tests/unit/test_group6_orchestrator_content.py).
"""

from __future__ import annotations

import math
from typing import Any

from app.core.jsregex import js_re, js_test
from app.core.jstext import js_trim
from app.modules.chat.orchestrator_support import (
    AYUSHMAN_IN_PERSON_ANSWER,
    AYUSHMAN_ONLINE_SECTION,
    CLINICAL_ADVICE_MESSAGE,
    VAY_VANDANA_IN_PERSON_ANSWER,
    VAY_VANDANA_VIDEO,
    apply_devanagari_medicine_wording,
    medicine_question_keys,
)
from app.modules.safety.messages import (
    MEDICINE_DOSE_MESSAGE,
    SIDE_EFFECT_MESSAGE,
    STILL_HIGH_ON_MEDICINES_MESSAGE,
    STOP_ALL_MEDICINES_MESSAGE,
    asks_to_stop_all_medicines,
    emergency_message,
    medicine_change_message,
)


def triage_content(language: str) -> dict[str, str]:
    summary = (
        "माफ़ कीजिए, मैं आपकी बात ठीक से समझ नहीं पाई। कृपया अपना सवाल दोबारा पूछें। आप ब्लड प्रेशर, शुगर, अपनी दवाइयों, स्वास्थ्य सेवाओं या सरकारी स्वास्थ्य योजनाओं के बारे में पूछ सकते हैं।"
        if language.startswith("hi")
        else "Sorry, I did not understand that. Please ask your question again. You can ask about blood pressure, sugar, your medicines, health services or government health schemes."
    )
    return {"summary": summary, language: summary}


def clinical_deflection_content(
    language: str, possible_emergency: bool = False, decision: str = "DOSE", input_text: str = ""
) -> dict[str, Any]:
    hindi = language.startswith("hi")
    lang = "hi" if hindi else "en"
    stop_all = STOP_ALL_MEDICINES_MESSAGE[lang]
    if possible_emergency:
        summary = emergency_message(input_text, hindi)
    elif decision == "SIDE_EFFECT":
        summary = SIDE_EFFECT_MESSAGE[lang]
    elif decision == "STILL_HIGH":
        summary = STILL_HIGH_ON_MEDICINES_MESSAGE[lang]
    elif decision in ("STOP_ALL", "MEDICINE"):
        summary = stop_all["summary"]
    elif decision == "CHANGE":
        summary = medicine_change_message(input_text, hindi)
    elif decision == "GENERAL":
        summary = CLINICAL_ADVICE_MESSAGE[lang]
    else:
        summary = MEDICINE_DOSE_MESSAGE[lang]
    out: dict[str, Any] = {"summary": summary, language: summary}
    if decision == "STOP_ALL" and not possible_emergency:
        out["sections"] = [{"body": stop_all["reminders"]}]
    out["actions"] = [
        {"label": "पास का अस्पताल ढूँढें" if hindi else "Find a nearby hospital", "action": "FIND_FACILITY"},
        {"label": "eSanjeevani", "action": "OPEN_ESANJEEVANI"},
    ]
    return out


def out_of_scope_content(language: str) -> dict[str, Any]:
    summary = (
        "माफ़ कीजिए, इस सवाल का सही जवाब मैं नहीं दे सकती। मैं ब्लड प्रेशर, शुगर, आपकी दवाइयों, स्वास्थ्य सेवाओं और सरकारी स्वास्थ्य योजनाओं के बारे में मदद कर सकती हूँ। सेहत से जुड़े दूसरे सवालों के लिए अपने क्षेत्र की आशा या नज़दीकी स्वास्थ्य केंद्र से पूछें।"
        if language.startswith("hi")
        else "Sorry, I cannot give a correct answer to this question. I can help with blood pressure, sugar, your medicines, health services and government health schemes. For other health questions, please ask the ASHA worker in your area or your nearest health centre."
    )
    return {"summary": summary, language: summary}


def normalize_prescription_reference(value: str) -> str:
    return js_re(r"[^\p{L}\p{N}]+", "gu").sub("", value.lower())


_NUM = r"^\d+(?:\.\d+)?$"


def match_verified_medicines(items: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    question = medicine_question_keys(text)

    def find_sequence(sequence: list[str]) -> int:
        if not sequence:
            return -1
        for start in range(len(question)):
            if all(start + off < len(question) and question[start + off] == w for off, w in enumerate(sequence)):
                return start
        return -1

    full = [item for item in items if find_sequence(medicine_question_keys(item["name"])) >= 0]
    if full:
        return full

    def brand_words(item: dict[str, Any]) -> list[str]:
        return [
            w
            for w in medicine_question_keys(item["name"])
            if not js_test(_NUM, "", w) and not js_test(r"^=(?:mg|mcg|ml|g|iu)$", "", w)
        ]

    def mentioned_without_other_strength(sequence: list[str]) -> bool:
        start = find_sequence(sequence)
        nxt = question[start + len(sequence)] if start >= 0 and start + len(sequence) < len(question) else ""
        return start >= 0 and not js_test(_NUM, "", nxt)

    brands = [item for item in items if mentioned_without_other_strength(brand_words(item))]
    if brands:
        return brands

    def first_word_matches(item: dict[str, Any]) -> bool:
        words = brand_words(item)
        first = words[0] if words else None
        return bool(first and not first.startswith("=") and mentioned_without_other_strength([first]))

    return [item for item in items if first_word_matches(item)]


def _js_number(text: str) -> float:
    """Number(s) for the pieces of "HH:MM"."""
    s = js_trim(text)
    if s == "":
        return 0.0
    try:
        return float(int(s, 0)) if s.lower().startswith(("0x", "0o", "0b")) else float(s)
    except ValueError:
        return math.nan


def patient_reminder_time(value: str, hindi: bool) -> str:
    parts = [_js_number(p) for p in value.split(":")]
    hours = parts[0] if parts else math.nan
    minutes = parts[1] if len(parts) > 1 else math.nan
    if not math.isfinite(hours) or not math.isfinite(minutes):
        return value
    if hours < 12:
        part = "सुबह" if hindi else "morning"
    elif hours < 17:
        part = "दोपहर" if hindi else "afternoon"
    else:
        part = "शाम" if hindi else "evening"
    hour = math.fmod(hours, 12) or 12
    h_txt = _fmt(hour)
    m_txt = _fmt(minutes).rjust(2, "0")
    return f"{part} {h_txt}:{m_txt} बजे" if hindi else f"{h_txt}:{m_txt} {'AM' if hours < 12 else 'PM'}"


def _fmt(n: float) -> str:
    from app.core.jsjson import _js_number as js_num

    return js_num(int(n) if float(n).is_integer() else n)


def patient_prescription_strength(value: str | None) -> str | None:
    if not value or not js_trim(value):
        return None
    normalized = js_re(r"(\d)\s*(mg|mcg|g|ml|iu)\b", "i").sub(
        lambda m: f"{m.group(1)} {m.group(2)}", js_trim(value), count=1
    )
    return None if js_test(_NUM, "", normalized) else normalized


def patient_prescription_frequency(value: str | None, hindi: bool) -> str | None:
    if not value or not js_trim(value):
        return None
    normalized = js_re(r"\s+", "g").sub(" ", js_re(r"[._-]+", "g").sub(" ", js_trim(value).lower()))
    if js_test(r"^(?:od|daily|once daily|once a day|1 time daily)$", "", normalized):
        return "दिन में 1 बार" if hindi else "once daily"
    if js_test(r"^(?:bd|bid|twice daily|twice a day|2 times daily)$", "", normalized):
        return "दिन में 2 बार" if hindi else "twice daily"
    if js_test(r"^(?:tds|tid|thrice daily|three times daily|3 times daily)$", "", normalized):
        return "दिन में 3 बार" if hindi else "three times daily"
    return js_trim(value)


def patient_prescription_timing(value: str | None, hindi: bool) -> str | None:
    if not value or not js_trim(value):
        return None
    normalized = js_trim(value).lower()
    if js_test(r"^(?:morning|सुबह)$", "", normalized):
        return "सुबह" if hindi else "morning"
    if js_test(r"^(?:afternoon|दोपहर)$", "", normalized):
        return "दोपहर" if hindi else "afternoon"
    if js_test(r"^(?:evening|शाम)$", "", normalized):
        return "शाम" if hindi else "evening"
    if js_test(r"^(?:night|bedtime|रात)$", "", normalized):
        return "रात" if hindi else "night"
    return js_trim(value)


def patient_prescription_medicine_line(medicine: dict[str, Any], hindi: bool) -> str:
    strength = patient_prescription_strength(medicine.get("strength"))
    name = " ".join(x for x in (medicine.get("name"), strength) if x)
    details = [
        x
        for x in (
            patient_prescription_frequency(medicine.get("frequency"), hindi),
            patient_prescription_timing(medicine.get("timingInstruction"), hindi),
            medicine.get("administrationInstruction"),
        )
        if x
    ]
    return f"{name} — {' • '.join(dict.fromkeys(details))}" if details else name


def unmatched_prescription_content(context: dict[str, Any] | None, language: str) -> dict[str, Any]:
    hindi = language.startswith("hi")
    bullets = [patient_prescription_medicine_line(m, hindi) for m in (context or {}).get("medicines", [])]
    if not context:
        summary = (
            "अभी आपकी कोई सेव की हुई पर्ची नहीं है। दवाइयों या जांच की जानकारी के लिए कृपया अपनी पर्ची अपलोड करें।"
            if hindi
            else "You do not have a saved prescription yet. Please upload one for medicine or test information."
        )
    elif bullets:
        summary = (
            "यह नाम आपकी पर्ची में नहीं मिला। आपकी पर्ची में ये दवाइयाँ हैं:"
            if hindi
            else "I could not find that name in your prescription. Your prescription has these medicines:"
        )
    else:
        summary = (
            "यह दवा या जांच आपकी अभी सेव की हुई पर्ची में नहीं मिली। कृपया पर्ची में लिखा नाम जांचें।"
            if hindi
            else "This medicine or test is not in your currently saved prescription. Please check the name on the prescription."
        )
    out: dict[str, Any] = {"summary": summary, language: summary}
    if bullets:
        out["sections"] = [{"bullets": bullets}]
    return out


def prescription_context_direct_content(
    context: dict[str, Any], resolution: dict[str, Any], language: str
) -> dict[str, Any]:
    hindi = language.startswith("hi")
    kind = resolution["kind"]
    if kind == "MEDICINE_LIST":
        bullets = [patient_prescription_medicine_line(m, hindi) for m in context["medicines"]]
        summary = (
            "आपकी अभी सेव की हुई पर्ची में ये दवाइयाँ लिखी हैं:"
            if hindi
            else "Your currently saved prescription lists these medicines:"
        )
        closing = (
            "अगर आप चाहें, तो मैं आपकी दवाइयों के सही समय पर आपको याद दिला सकती हूँ।"
            if hindi
            else "If you would like, I can remind you when it is time to take your medicines."
        )
        return {
            "summary": summary,
            language: summary,
            "sections": [
                {"title": "पर्ची की दवाइयाँ" if hindi else "Prescription medicines", "bullets": bullets},
                {"body": closing},
            ],
        }
    if kind == "INVESTIGATION_LIST":
        bullets = [item["name"] for item in context["investigations"]]
        if bullets:
            summary = "आपकी सेव की हुई पर्ची में ये जांचें लिखी हैं:" if hindi else "Your saved prescription lists these tests:"
        else:
            summary = (
                "आपकी सेव की हुई पर्ची में कोई जांच नहीं लिखी है।"
                if hindi
                else "No tests are listed in your saved prescription."
            )
        out: dict[str, Any] = {"summary": summary, language: summary}
        if bullets:
            out["sections"] = [{"title": "जांचें" if hindi else "Tests", "bullets": bullets}]
        return out
    if kind == "MEDICINE_FACT":
        medicine = resolution["medicine"]
        not_recorded = "दर्ज नहीं" if hindi else "not recorded"
        bullets = [
            f"{'पर्ची के अनुसार कितनी बार' if hindi else 'Prescribed frequency'}: "
            f"{patient_prescription_frequency(medicine.get('frequency'), hindi) or not_recorded}",
            f"{'पर्ची में लिखा समय' if hindi else 'Prescribed timing'}: "
            f"{patient_prescription_timing(medicine.get('timingInstruction'), hindi) or not_recorded}",
        ]
        reminders = [
            r
            for r in context["reminders"]
            if normalize_prescription_reference(r["medicineName"]) == normalize_prescription_reference(medicine["name"])
        ]
        if reminders:
            times = [patient_reminder_time(t, hindi) for r in reminders for t in r["reminderTimes"]]
            bullets.append(f"{'फ़ोन पर सेव रिमाइंडर' if hindi else 'Device reminder'}: {', '.join(times)}")
        summary = (
            f"{medicine['name']} के बारे में आपकी पर्ची और फ़ोन में यह लिखा है:"
            if hindi
            else f"Recorded prescription and phone information for {medicine['name']}:"
        )
        return {
            "summary": summary,
            language: summary,
            "sections": [{"title": "पर्ची में लिखी जानकारी" if hindi else "Prescription information", "bullets": bullets}],
        }
    medicine = resolution.get("medicine")
    reminders = (
        [
            r
            for r in context["reminders"]
            if normalize_prescription_reference(r["medicineName"]) == normalize_prescription_reference(medicine["name"])
        ]
        if medicine
        else context["reminders"]
    )
    bullets = [
        f"{r['medicineName']}: {', '.join(patient_reminder_time(t, hindi) for t in r['reminderTimes'])}"
        for r in reminders
    ]
    if bullets:
        summary = "आपके सेव किए हुए रिमाइंडर:" if hindi else "Your saved reminders:"
    elif context.get("remindersUnavailable"):
        summary = (
            "आपकी दवाइयाँ मंज़ूर हैं, पर रिमाइंडर का समय अभी यहाँ नहीं दिख रहा। “दवाइयाँ” वाला हिस्सा खोलें।"
            if hindi
            else "Your medicines are verified, but saved reminder times are unavailable here right now. Open Medicines to sync them."
        )
    elif medicine:
        summary = (
            "यह दवा मंज़ूर है, पर इसके रिमाइंडर का समय अभी नहीं चुना गया है।"
            if hindi
            else "This medicine is verified, but no reminder time has been selected for it yet."
        )
    else:
        summary = (
            "आपकी दवाइयाँ मंज़ूर हैं, पर आपने अभी रिमाइंडर का समय नहीं चुना है।"
            if hindi
            else "Your medicines are verified, but you have not selected reminder times yet."
        )
    out = {"summary": summary, language: summary}
    if bullets:
        out["sections"] = [{"title": "दवा रिमाइंडर" if hindi else "Medicine reminders", "bullets": bullets}]
    return out


def with_both_card_application_routes(
    content: dict[str, Any], hindi: bool, replace_unverified: bool, senior_card: bool = False
) -> dict[str, Any]:
    lang = "hi" if hindi else "en"
    online = AYUSHMAN_ONLINE_SECTION[lang]
    extra = [dict(VAY_VANDANA_VIDEO[lang])] if senior_card else []
    if replace_unverified or senior_card:
        in_person = (VAY_VANDANA_IN_PERSON_ANSWER if senior_card else AYUSHMAN_IN_PERSON_ANSWER)[lang]
        return {
            "summary": in_person["summary"],
            "sections": [{"title": in_person["title"], "bullets": in_person["bullets"]}, dict(online), *extra],
        }
    sections = content["sections"] if isinstance(content.get("sections"), list) else []
    if any(isinstance(s, dict) and s.get("body") == online["body"] for s in sections):
        return content
    return {**content, "sections": [*sections, dict(online), *extra]}


# ---- resolvePrescriptionContextQuestion ------------------------------------------------------------------

_P = {
    "missed": r"(?:(?:दवा|दवाई|गोली|खुराक).{0,32}(?:भूल|छूट)|(?:भूल|छूट).{0,32}(?:दवा|दवाई|गोली|खुराक)|\b(?:dawai|dawa|medicine|medication|tablet|pill|dose)\b.{0,40}\b(?:bhool|forgot|miss(?:ed)?|skip(?:ped)?)\b|\b(?:bhool|forgot|miss(?:ed)?|skip(?:ped)?)\b.{0,40}\b(?:dawai|dawa|medicine|medication|tablet|pill|dose)\b)",
    "dose_action": r"(?:\b(?:abhi|now)\b.{0,20}\b(?:le|lu|loon|lena|take)\b|\b(?:do|two|2|double|agli|next)\b.{0,20}\b(?:tablet|pill|dose|khurak|goli|skip|le|lu|take)\b|(?:अभी|अब).{0,20}(?:ले|लूं|लूँ|लेना)|(?:दो|दोगुनी|अगली).{0,20}(?:गोली|खुराक|दवा|छोड़|स्किप|ले|लूं|लूँ))",
    "treatment_change": r"(?:\b(?:stop|start|increase|decrease|change|adjust|double|band|badhau|badha|ghatau|ghata)\b|बंद|शुरू|बढ़ा|घटा|बदल|दोगुनी)",
    "after_miss": r"(?:\b(?:ab|now|what)\b.{0,20}\b(?:kya|what|karu|karoon|do|take|skip)\b|(?:अब|तो|फिर).{0,20}(?:क्या\s*करूँ|क्या\s*करूं|ले\s*लूं|ले\s*लूँ|छोड़\s*दूं|स्किप)|\bkya\s*kar(?:u|un|oon|en)\b|क्या\s*कर(?:ूँ|ूं|ें))",
    "generic_medicine_ref": r"(?:\b(?:medicines?|medications?|doses?|dosage|tablets?|pills?|dawai|dawa|khurak|goli)\b|दवा|दवाई|गोली|खुराक|टैबलेट)",
    "named_change": r"(?:\b(?:band|start|change|badha|badhau|ghata|ghatau)\s*(?:kar)?\s*(?:du|dun|doon|lu|loon|sakta|sakti)\b|(?:बंद|शुरू|बदल|बढ़ा|घटा)\s*(?:कर)?\s*(?:दूं|दूँ|लूं|लूँ|सकता|सकती))",
    "strength_sub": r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|ml|g)\b.{0,48}\b(?:instead|replace|rather|jagah|badle)\b.{0,48}\b\d+(?:\.\d+)?\s*(?:mg|mcg|ml|g)\b|\b(?:jagah|badle|instead|replace)\b.{0,48}\b\d+(?:\.\d+)?\s*(?:mg|mcg|ml|g)\b",
    "correction": r"\b(?:galti|galat|accidental(?:ly)?|mistake|wrong)\b.{0,45}\b(?:taken|mark|le\s*li|liya)\b|गलती.{0,45}(?:ले ली|मार्क|दर्ज)",
    "streak": r"\b(?:streak|lagatar|continuous)\b|लगातार.{0,25}(?:दिन|दवा)|स्ट्रीक",
    "pending": r"\b(?:pending|remaining|left to take|baaki|baki)\b|बाकी|लंबित",
    "missed_word": r"\b(?:missed|skipped|bhool|chhoot)\b|छूट|भूल",
    "missed_list": r"\b(?:show|list|dikhao|kal|yesterday|which|kaunsi|konsi)\b|दिखाओ|कौनसी|कौन\s*सी|कल",
    "refill": r"\b(?:refill|run(?:ning)? out|finished|khatam|stock)\b|खत्म|समाप्त",
    "status": r"(?:\b(?:prescription|parchi)\b|पर्ची).{0,40}(?:\b(?:status|verify|verified|verification|approved|reviewed|check|pending)\b|स्थिति|जाँच|जांच|सत्यापित|मंजूर|मंज़ूर)|(?:\b(?:status|verification)\b|स्थिति).{0,35}(?:\b(?:prescription|parchi)\b|पर्ची)|^(?:my\s+prescription|meri\s+parchi|मेरी\s+पर्ची)[?.!]*$",
    "generic_list_medicine": r"(?:\b(?:my|meri|mera|mere|show|list|batao|dikhao)\b.{0,35}\b(?:medicine|medicines|medication|medications|dawa|dawai|dawain|dawaiyan)\b|\b(?:medicine|medicines|medication|medications|dawa|dawai|dawain|dawaiyan)\b.{0,30}\b(?:schedule|routine|timing|time|kab|list|show|batao|dikhao)\b|मेरी?\s*दवा(?:इ|ई)?(?:यां|याँ|यों|ओं|एं|एँ)?|दवा(?:इ|ई)?(?:यां|याँ|यों|ओं|एं|एँ)?.{0,20}(?:समय|कब|दिखा|बताओ))",
    "generic_timing": r"(?:\b(?:schedule|routine|timing|time|kab|samay)\b|समय|कब)",
    "today": r"(?:आज\s*की|aaj\s*ki|today(?:'s)?)\s*(?:दवा|दवाई|दवाइयाँ|dawa|dawai|medicines?)",
    "what_taking": r"\bwhat\s+(?:medicines|medications)\s+am\s+i\s+taking\b",
    "bare_list": r"^(?:my\s+)?(?:medicine|medicines|medication|medications|dawa|dawai|दवा|दवाई)(?:\s+(?:please|बताओ|दिखाओ))?\s*[?.!]*$",
    "refers": r"(?:\b(?:ye|yeh|this|it|iski|iska|iske)\b|इसे|इसकी|इसका|इसके|ये|यह)",
    "reminder": r"(?:reminder|रिमाइंडर)",
    "timing": r"(?:\b(?:kab|when|samay)\b|कब\s*(?:लेना|लेनी|लूं|लूँ|लें|है|होगा)|कितने बजे|timing|time|समय)",
    "asks_list": r"(?:कौन\s*सी\s*दवा|कौनसी\s*दवाई|meri\s*(?:kaunsi|konsi)\s*(?:dawai|medicine)|my\s*medicines|medicines?\s*(?:are|in))",
    "test_list": r"(?:कौन\s*सा\s*(?:test|टेस्ट|जांच)|kaunsa\s*(?:test|investigation)|which\s*(?:test|investigation)|prescription.*(?:test|जांच)|(?:test|जांच).*(?:prescription|पर्ची))",
    "general_use": r"(?:किस\s*(?:लिए|काम)|kis\s*(?:liye|liye)|क्या\s*(?:करती|करता|है)|kya\s*(?:karti|karta)|what\s*(?:does|is)|why\s*(?:is|was)|use\s*(?:करते|करती|hoti|hota|hai)|काम\s*(?:की|का|है)|side\s*effects?|नुकसान)",
    "bp_medicine": r"(?:\b(?:bp|blood\s*pressure)\b|बीपी|ब्लड प्रेशर).*(?:दवा|दवाई|medicine)|(?:दवा|दवाई|medicine).*(?:\b(?:bp|blood\s*pressure)\b|बीपी|ब्लड प्रेशर)",
}


def _t(key: str, text: str) -> bool:
    return js_test(_P[key], "i", text)


def resolve_prescription_context_question(
    context: dict[str, Any] | None, raw_input: str, language: str
) -> dict[str, Any] | None:
    """Resolves prescription-only references locally; the input never goes to Gemini."""
    text = apply_devanagari_medicine_wording(raw_input)
    normalized = normalize_prescription_reference(text)
    missed = _t("missed", text)
    dose_action = _t("dose_action", text)
    treatment_change = _t("treatment_change", text)
    after_miss = _t("after_miss", text)
    generic_ref = _t("generic_medicine_ref", text)
    named_change = _t("named_change", text)
    strength_sub = _t("strength_sub", text)
    if strength_sub or dose_action or (missed and after_miss) or (treatment_change and (generic_ref or named_change)):
        decision = (
            "DOSE"
            if strength_sub or dose_action or (missed and after_miss)
            else "STOP_ALL"
            if asks_to_stop_all_medicines(text)
            else "CHANGE"
        )
        return {"kind": "CLINICAL_MEDICATION_DECISION", "decision": decision}
    if _t("correction", text):
        return {"kind": "ADHERENCE_STATUS", "question": "CORRECTION"}
    if _t("streak", text):
        return {"kind": "ADHERENCE_STATUS", "question": "STREAK"}
    if _t("pending", text) and generic_ref:
        return {"kind": "ADHERENCE_STATUS", "question": "PENDING"}
    if (missed or (generic_ref and _t("missed_word", text))) and _t("missed_list", text):
        return {"kind": "ADHERENCE_STATUS", "question": "MISSED"}
    if _t("refill", text) and generic_ref:
        return {"kind": "REFILL_SUPPORT"}
    if js_test(_P["status"], "i", js_trim(text)):
        return {"kind": "PRESCRIPTION_STATUS"}
    generic_medicine = _t("generic_list_medicine", text)
    generic_timing = _t("generic_timing", text)
    generic_list = (
        generic_medicine or _t("today", text) or _t("what_taking", text) or js_test(_P["bare_list"], "i", js_trim(text))
    )
    if not context or (not context.get("medicines") and not context.get("investigations")):
        if generic_list:
            return {"kind": "REMINDER_FACT" if generic_timing else "MEDICINE_LIST"}
        return None

    def mentions(items: list[dict[str, Any]]) -> dict[str, Any] | None:
        return next((i for i in items if normalize_prescription_reference(i["name"]) in normalized), None)

    refers = _t("refers", text)
    matches = match_verified_medicines(context["medicines"], text)
    if len(matches) > 1:
        return {"kind": "MEDICINE_LIST"}
    medicine = matches[0] if matches else None
    if medicine is None and refers and context.get("lastReferencedMedicine"):
        medicine = next((m for m in context["medicines"] if m["name"] == context["lastReferencedMedicine"]), None)
    investigation = mentions(context["investigations"])
    if investigation is None and refers and context.get("lastReferencedInvestigation"):
        investigation = next(
            (i for i in context["investigations"] if i["name"] == context["lastReferencedInvestigation"]), None
        )
    is_reminder = _t("reminder", text)
    asks_timing = _t("timing", text)
    specific_dose_safety = bool(medicine and (dose_action or treatment_change))
    asks_list = generic_list or _t("asks_list", text)
    asks_test_list = _t("test_list", text)
    general_use = _t("general_use", text)
    bp_medicine = _t("bp_medicine", text)
    hindi = language.startswith("hi")
    if (specific_dose_safety or treatment_change) and medicine:
        return {"kind": "CLINICAL_MEDICATION_DECISION", "decision": "DOSE" if dose_action else "CHANGE"}
    if is_reminder or (generic_list and generic_timing):
        out: dict[str, Any] = {"kind": "REMINDER_FACT"}
        if medicine is not None:
            out["medicine"] = medicine
        return out
    if asks_timing and not medicine and generic_list and context["medicines"]:
        return {"kind": "REMINDER_FACT"}
    if asks_test_list:
        return {"kind": "INVESTIGATION_LIST"}
    if investigation and general_use:
        return {
            "kind": "INVESTIGATION_EDUCATION",
            "investigation": investigation,
            "question": "यह जांच आम तौर पर क्या मापती है? सरल हिंदी में समझाएं।"
            if hindi
            else "What does this test generally measure? Explain simply.",
        }
    if bp_medicine and context["medicines"]:
        return {
            "kind": "MEDICINE_FOR_BP",
            "medicines": context["medicines"],
            "question": "इनमें से कौन-सी दवा आम तौर पर ब्लड प्रेशर नियंत्रित करने के लिए इस्तेमाल होती है? किसी व्यक्तिगत निदान का अनुमान न लगाएं।"
            if hindi
            else "Which listed medicine is commonly used for blood-pressure control? Do not infer a personal diagnosis.",
        }
    if medicine and general_use:
        return {
            "kind": "MEDICINE_EDUCATION",
            "medicine": medicine,
            "question": "यह दवा आम तौर पर किस लिए इस्तेमाल की जाती है? सरल हिंदी में समझाएं।"
            if hindi
            else "What is this medicine commonly used for? Explain simply.",
        }
    if medicine and asks_timing:
        return {"kind": "MEDICINE_FACT", "medicine": medicine}
    if asks_list:
        return {"kind": "MEDICINE_LIST"}
    if medicine:
        return {"kind": "MEDICINE_FACT", "medicine": medicine}
    return None
