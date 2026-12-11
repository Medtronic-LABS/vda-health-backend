"""Patient response formatting. Ported from src/conversations/formatters/conversation-response.formatter.ts.

Builds `patient_text`, `spoken_summary` and the language keys, strips internal retrieval fields, and attaches
ClinicalContext cards. JavaScript object semantics are kept: keys holding `undefined` are dropped from JSON
(app.core.jsjson.UNDEFINED), spreads keep key order.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from app.core.jsjson import UNDEFINED
from app.core.jsregex import js_re, js_test
from app.core.jstext import js_trim
from app.modules.knowledge.terminology import TerminologyResolverService

HINGLISH_WORDS = {
    "hai", "hain", "kya", "kaise", "kaisa", "kyun", "kyon", "mujhe", "meri", "mera", "mere", "mein", "nahi", "nahin",
    "kab", "kahan", "kaha", "karna", "karu", "karun", "karein", "chahiye", "batao", "samjhao", "dawai", "dawa", "ka",
    "ki", "ke", "ko", "aur", "bhi", "tha", "thi", "hota", "hoti", "liye", "wala", "wali",
}  # fmt: skip

INTERNAL_FIELDS = [
    "knowledge_sources", "scheme_results", "matchedChunks", "matched_chunks", "retrievalTrace", "retrieval_trace",
    "formattedKnowledgePrompt", "raw_content", "rawContent", "metadata", "sources", "documentId", "sourceDocumentId",
    "embedding",
]  # fmt: skip


def explicitly_requested_language(text: str | None) -> str | None:
    """Replies follow the profile language unless the patient explicitly asks for one."""
    if not text:
        return None
    value = unicodedata.normalize("NFD", text).replace("़", "").lower()
    if js_test(
        r"\bin\s+(?:simple\s+|easy\s+|plain\s+)?hindi\b|\bhindi\s+(?:me|mein|main)\b|हिंदी\s*में|हिन्दी\s*में", "u", value
    ):
        return "hi"
    if js_test(
        r"\bin\s+(?:simple\s+|easy\s+|plain\s+)?english\b|\benglish\s+(?:me|mein|main)\b|अंग्रेजी\s*में|इंग्लिश\s*में",
        "u",
        value,
    ):
        return "en"
    return None


def _defined(v: Any) -> bool:
    return v is not None and v is not UNDEFINED


def _s(v: Any) -> bool:
    """typeof v === 'string' && Boolean(v.trim())"""
    return isinstance(v, str) and bool(js_trim(v))


class ConversationResponseFormatter:
    def __init__(self) -> None:
        self.terminology = TerminologyResolverService()

    # ---- text ----------------------------------------------------------------------------------------------
    @staticmethod
    def normalized_text(value: str) -> str:
        return js_trim(value).lower()

    def patient_facing_text(self, content: dict[str, Any]) -> str:
        parts = [content.get("summary")]
        for section in content.get("sections") or []:
            if not _defined(section):
                continue
            items = [section.get("title"), section.get("body"), *[f"• {b}" for b in (section.get("bullets") or [])]]
            section_parts = [v for v in items if _s(v)]
            if section_parts:
                parts.append("\n".join(section_parts))
        before_cards = self.normalized_text("\n\n".join(_js_join_item(p) for p in parts))
        names = self.medication_names(content.get("medications"))
        for card in content.get("cards") or []:
            if self.is_medication_card_already_explained(card, names, before_cards):
                continue
            card_parts = [v for v in (card.get("title"), card.get("value"), card.get("subtitle")) if _s(v)]
            if card_parts:
                parts.append(": ".join(card_parts))
        return "\n\n".join(_js_join_item(p) for p in parts)

    def spoken_text(self, content: dict[str, Any]) -> str:
        names = self.medication_names(content.get("medications"))
        shown = self.normalized_text(self.patient_facing_text({**content, "cards": []}))
        parts: list[Any] = [content.get("summary")]
        for section in content.get("sections") or []:
            parts.extend([section.get("body") or "", *(section.get("bullets") or [])])
        for card in content.get("cards") or []:
            if self.is_medication_card_already_explained(card, names, shown):
                continue
            parts.append(
                ", ".join(v for v in (card.get("title"), card.get("value")) if isinstance(v, str) and js_trim(v))
            )
        cleaned = []
        for part in parts:
            text = part if isinstance(part, str) and part else ""
            text = js_re(r"\s*[([][^)\]]*[)\]]", "gu").sub("", text)
            text = js_re(r"https?:\/\/\S+", "gu").sub("", text)
            text = js_re(r"[•*#_]+", "gu").sub(" ", text)
            text = js_trim(js_re(r"\s+", "gu").sub(" ", text))
            if text:
                cleaned.append(text)
        return " ".join(
            t if js_test(r"[.!?।:]$", "u", t) else f"{t}{'।' if js_test(r'[ऀ-ॿ]', 'u', t) else '.'}" for t in cleaned
        )

    def language_switch_note(self, profile_language: str | None, input_text: str | None) -> str | None:
        asked = self.input_language(input_text)
        if not asked or not profile_language:
            return None
        if explicitly_requested_language(input_text):
            return None
        if profile_language.startswith("hi") and asked == "en":
            return "आप चाहें तो प्रोफ़ाइल में भाषा बदलकर अंग्रेज़ी में जवाब पा सकते हैं।"
        if profile_language.startswith("en") and asked == "hi":
            return "You can change the language to Hindi in your Profile to get answers in Hindi."
        return None

    @staticmethod
    def input_language(text: str | None) -> str | None:
        if not text or not js_trim(text):
            return None
        if js_test(r"[ऀ-ॿ]", "u", text):
            return "hi"
        words = js_re(r"[a-z]+", "g").findall(text.lower())
        if any(w in HINGLISH_WORDS for w in words):
            return "hi"
        return "en" if len(words) >= 3 else None

    @staticmethod
    def meets_response_requirements(content: dict[str, Any], requirements: list[str]) -> bool:
        sections = content.get("sections") or []
        cards = content.get("cards") or []
        if "GROUNDED_GUIDANCE" in requirements and sum(len(s.get("bullets") or []) for s in sections) < 2:
            return False
        if "ALL_RECORD_ITEMS" in requirements and not (cards or sections):
            return False
        return not ("CARE_PLAN_ITEMS" in requirements and not (sections or cards))

    @staticmethod
    def word_count(text: str) -> int:
        return len([w for w in js_re(r"\s+").split(js_trim(text)) if w])

    def medication_names(self, medications: Any) -> list[str]:
        if not isinstance(medications, list):
            return []
        names = []
        for m in medications:
            for name in (m.get("name"), m.get("medicationName")) if isinstance(m, dict) else ():
                if isinstance(name, str) and js_trim(name):
                    names.append(self.normalized_text(name))
        return names

    def is_medication_card_already_explained(self, card: dict[str, Any], names: list[str], text: str) -> bool:
        title = self.normalized_text(card["title"]) if isinstance(card.get("title"), str) else ""
        if not title or title not in names:
            return False
        return title in text

    @staticmethod
    def contains_internal_retrieval_material(text: str) -> bool:
        return (
            js_test(r"(?:^|\n)\s*(?:title|source|domain|content)\s*:", "i", text)
            or js_test(r"\b[\w.-]+\.(?:pdf|docx|txt|md|csv)\b", "i", text)
            or js_test(r"\[(?:knowledge source|authorized knowledge source|deterministic scheme facts)\]", "i", text)
        )

    def safe_patient_text(self, value: Any) -> Any:
        if not isinstance(value, str):
            return UNDEFINED
        text = self.terminology.sanitize_bureaucratic_terms(js_trim(value))
        return text if text and not self.contains_internal_retrieval_material(text) else UNDEFINED

    # ---- generated content -----------------------------------------------------------------------------
    def normalize_generated_content(self, generated: Any) -> dict[str, Any] | None:
        # !generated || typeof generated !== 'object' -> null; an array is an object with no `summary` -> null too
        return self._normalize(generated) if isinstance(generated, dict) else None

    def _normalize(self, candidate: dict[str, Any]) -> dict[str, Any] | None:
        raw_summary = js_trim(candidate["summary"]) if isinstance(candidate.get("summary"), str) else ""
        summary = self.terminology.sanitize_bureaucratic_terms(raw_summary)
        if not summary or self.word_count(summary) > 120 or self.contains_internal_retrieval_material(summary):
            return None
        norm_summary = self.normalized_text(summary)
        sections: Any = UNDEFINED
        if isinstance(candidate.get("sections"), list):
            built = []
            for s in [_obj(x) for x in candidate["sections"] if isinstance(x, dict | list)][:3]:
                bullets: Any = UNDEFINED
                if isinstance(s.get("bullets"), list):
                    bullets = [b for b in (self.safe_patient_text(x) for x in s["bullets"]) if _defined(b) and b][:3]
                title, body = self.safe_patient_text(s.get("title")), self.safe_patient_text(s.get("body"))
                section: dict[str, Any] = {
                    "title": title if _defined(title) and self.normalized_text(title) != norm_summary else UNDEFINED,
                    "body": body if _defined(body) and self.normalized_text(body) != norm_summary else UNDEFINED,
                    "bullets": UNDEFINED,
                }
                if bullets is not UNDEFINED:
                    norms = [self.normalized_text(b) for b in bullets]
                    section["bullets"] = [
                        b for i, b in enumerate(bullets) if norms[i] != norm_summary and norms.index(norms[i]) == i
                    ]
                if (
                    _defined(section["title"])
                    or _defined(section["body"])
                    or (section["bullets"] is not UNDEFINED and section["bullets"])
                ):
                    built.append(section)
            sections = built
        points_left = 3
        for section in sections if sections is not UNDEFINED else []:
            if section["bullets"] is not UNDEFINED:
                section["bullets"] = section["bullets"][: max(0, points_left)]
                points_left -= len(section["bullets"])
        cards: Any = UNDEFINED
        if isinstance(candidate.get("cards"), list):
            cards = [
                {
                    "title": self.safe_patient_text(c.get("title")),
                    "value": self.safe_patient_text(c.get("value")),
                    "subtitle": self.safe_patient_text(c.get("subtitle")),
                }
                for c in [_obj(x) for x in candidate["cards"] if isinstance(x, dict | list)][:5]
            ]
        actions: Any = UNDEFINED
        if isinstance(candidate.get("actions"), list):
            raw = [
                a
                for a in candidate["actions"]
                if isinstance(a, dict) and isinstance(a.get("label"), str) and isinstance(a.get("action"), str)
            ][:2]
            mapped = []
            for a in raw:
                label, action = self.safe_patient_text(a["label"]), self.safe_patient_text(a["action"])
                item = {
                    "label": label if _defined(label) and label else "",
                    "action": action if _defined(action) and action else "",
                }
                if item["label"] and item["action"]:
                    mapped.append(item)
            actions = mapped
        return {"summary": summary, "sections": sections, "cards": cards, "actions": actions}

    # ---- the patient response ---------------------------------------------------------------------------
    def format_response(
        self,
        *,
        response_type: str,
        content: dict[str, Any],
        intent: str | None,
        selected_agent: str | None,
        safety_status: str,
        clinical_context: dict[str, Any] | None = None,
        language: str | None = None,
        input_text: str | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = dict(content)
        for key in INTERNAL_FIELDS:
            out.pop(key, None)
        intent_s = intent or ""
        if clinical_context:
            meds = clinical_context.get("medications") or []
            if ("MEDICATION" in intent_s or intent in ("MEDICATION_QUERY", "ADHERENCE_QUERY")) and meds:
                out["medications"] = [
                    {
                        "name": m.get("medicationName", UNDEFINED),
                        "dosage": m.get("dosage", UNDEFINED),
                        "frequency": m.get("frequency", UNDEFINED),
                        "status": m.get("status", UNDEFINED),
                    }
                    for m in meds
                ]
                out["cards"] = [
                    {
                        "title": m.get("medicationName", UNDEFINED),
                        "value": m.get("dosage") or UNDEFINED,
                        "subtitle": " · ".join(x for x in (m.get("frequency"), m.get("route")) if x) or UNDEFINED,
                    }
                    for m in meds[:5]
                ]
            labs = clinical_context.get("labResults") or []
            if ("LAB" in intent_s or intent in ("LAB_RESULT_QUERY", "LAB_REPORT_QUERY")) and labs:

                def governed(lab: dict[str, Any]) -> bool:
                    return lab.get("interpretationProvenance") == "GOVERNED"

                out["lab_results"] = [
                    {
                        "test_name": lab.get("testName", UNDEFINED),
                        "value": lab.get("value", UNDEFINED),
                        "unit": lab.get("unit", UNDEFINED),
                        "reference_range": lab.get("referenceRange", UNDEFINED),
                        "observation_date": lab.get("observationDate", UNDEFINED),
                        "interpretation": lab.get("interpretation", UNDEFINED) if governed(lab) else None,
                    }
                    for lab in labs[:3]
                ]
                out["cards"] = [
                    {
                        "title": lab.get("testName", UNDEFINED),
                        "value": " ".join(str(x) for x in (lab.get("value"), lab.get("unit")) if x),
                        "subtitle": (
                            lab.get("interpretation") or lab.get("referenceRange") or UNDEFINED
                            if governed(lab)
                            else lab.get("referenceRange") or UNDEFINED
                        ),
                    }
                    for lab in labs[:3]
                ]
            diagnoses = clinical_context.get("diagnoses") or []
            if ("DIAGNOSIS" in intent_s or intent == "DIAGNOSIS_QUERY") and diagnoses:
                out["diagnoses"] = [
                    {
                        "condition_name": d.get("conditionName", UNDEFINED),
                        "severity": d.get("severity", UNDEFINED),
                        "onset_date": d.get("onsetDate", UNDEFINED),
                        "status": d.get("status", UNDEFINED),
                    }
                    for d in diagnoses
                ]
            allergies = clinical_context.get("allergies") or []
            if ("ALLERGY" in intent_s or intent == "ALLERGY_QUERY") and allergies:
                out["allergies"] = [
                    {
                        "allergen": a.get("allergen", UNDEFINED),
                        "reaction_type": a.get("reactionType", UNDEFINED),
                        "severity": a.get("severity", UNDEFINED),
                        "status": a.get("status", UNDEFINED),
                    }
                    for a in allergies
                ]
        if intent == "PRESCRIPTION_QUERY":
            prescription = content.get("prescription")
            medicines = prescription.get("medications") if isinstance(prescription, dict) else None
            if isinstance(medicines, list):

                def pick(item: dict[str, Any], *keys: str) -> Any:
                    for k in keys:
                        if isinstance(item.get(k), str):
                            return item[k]
                    return UNDEFINED

                out["cards"] = [
                    {
                        "title": pick(item, "medicationName", "name"),
                        "value": pick(item, "dosage", "strength"),
                        "subtitle": pick(item, "frequency", "instructions"),
                    }
                    for item in medicines[:12]
                    if isinstance(item, dict)
                ]
        for src, dst in (
            ("medications", "medications"),
            ("lab_results", "lab_results"),
            ("labResults", "lab_results"),
            ("diagnoses", "diagnoses"),
            ("allergies", "allergies"),
        ):
            if src in content and content[src] is not UNDEFINED:
                out[dst] = content[src]
        summary = out.get("summary") if isinstance(out.get("summary"), str) else None
        if summary:
            out["summary"] = summary
            note = self.language_switch_note(language, input_text)
            if note and note not in summary:
                out["summary"] = f"{summary}\n\n{note}"
            out["patient_text"] = self.patient_facing_text(out)
            out["spoken_summary"] = self.spoken_text(out)
            out[language or "en"] = out["patient_text"]
        hi_text, en_text = out.get("hi"), out.get("en")
        if isinstance(en_text, str) and js_test(r"[ऀ-ॿ]", "u", en_text):
            out.pop("en", None)
        if (
            isinstance(hi_text, str)
            and not js_test(r"[ऀ-ॿ]", "u", hi_text)
            and isinstance(en_text, str)
            and hi_text == en_text
        ):
            out.pop("hi", None)
        return {
            "response_type": response_type,
            "content": out,
            "intent": intent,
            "selected_agent": selected_agent,
            "safety_status": safety_status,
        }


def _obj(value: Any) -> dict[str, Any]:
    """An array passes JS `typeof x === 'object'` but has none of the named properties."""
    return value if isinstance(value, dict) else {}


def _js_join_item(value: Any) -> str:
    """Array.prototype.join converts undefined/null to ''."""
    if value is None or value is UNDEFINED:
        return ""
    return value if isinstance(value, str) else str(value)
