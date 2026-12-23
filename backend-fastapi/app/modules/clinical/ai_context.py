"""ClinicalAiContextBuilder: ClinicalContext -> minimized, PII-stripped model-facing context and its prompt block.

Ported from src/ai/context/clinical-ai-context.builder.ts.
"""

from __future__ import annotations

from typing import Any

from app.core.jsjson import UNDEFINED, js_stringify, js_to_iso
from app.core.jstext import js_str, js_trim
from app.modules.clinical.jsvalue import is_nullish, prop, truthy

MinimizedAiContext = dict[str, Any]


def _get(obj: Any, key: str) -> Any:
    """obj.key (throws on null/undefined, like the old code)"""
    return prop(obj, key)


def _day(value: Any) -> str | None:
    """value ? value.toISOString().split('T')[0] : null"""
    return js_to_iso(value).split("T")[0] if truthy(value) else None


def _non_empty(value: Any) -> bool:
    """value && value.length > 0"""
    return truthy(value) and isinstance(value, list) and len(value) > 0


def build_minimized_context(context: Any, language: Any = "hi") -> MinimizedAiContext:
    """ClinicalAiContextBuilder.buildMinimizedContext(context, language = 'hi'). Never exposes ABHA, patient or
    provider identifiers, or sourceRef."""
    if language is UNDEFINED:
        language = "hi"
    if not truthy(context):
        return {"intent": "UNKNOWN", "language": language, "unavailableCategories": [], "hasRecords": False}

    unavailable = _get(context, "unavailableCategories")
    out: MinimizedAiContext = {
        "intent": _get(context, "intent"),
        "language": language,
        "unavailableCategories": unavailable if truthy(unavailable) else [],
        "hasRecords": False,
    }

    medications = _get(context, "medications")
    if _non_empty(medications):
        out["medications"] = [
            {
                "name": _get(m, "medicationName"),
                "dosage": _get(m, "dosage"),
                "frequency": _get(m, "frequency"),
                "status": _get(m, "status"),
            }
            for m in medications
        ]
        out["hasRecords"] = True

    prescriptions = _get(context, "prescriptions")
    if _non_empty(prescriptions):
        out["prescriptions"] = [
            {
                "name": _get(p, "medicationName"),
                "date": _day(_get(p, "prescriptionDate")),
                "instructions": _get(p, "instructions"),
                "status": _get(p, "status"),
            }
            for p in prescriptions
        ]
        out["hasRecords"] = True

    diagnoses = _get(context, "diagnoses")
    if _non_empty(diagnoses):
        out["diagnoses"] = [
            {
                "condition": _get(d, "conditionName"),
                "status": _get(d, "status"),
                "onsetDate": _day(_get(d, "onsetDate")),
            }
            for d in diagnoses
        ]
        out["hasRecords"] = True

    labs = _get(context, "labResults")
    if _non_empty(labs):
        out["labResults"] = [
            {
                "test": _get(lab, "testName"),
                "value": _get(lab, "value"),
                "unit": _get(lab, "unit"),
                "interpretation": _get(lab, "interpretation"),
                "interpretationProvenance": _get(lab, "interpretationProvenance"),
                "date": _day(_get(lab, "observationDate")),
            }
            for lab in labs
        ]
        out["hasRecords"] = True

    plans = _get(context, "carePlans")
    if _non_empty(plans):
        out["carePlans"] = [
            {"category": _get(c, "category"), "status": _get(c, "status"), "activities": _get(c, "activities")}
            for c in plans
        ]
        out["hasRecords"] = True

    allergies = _get(context, "allergies")
    if _non_empty(allergies):
        out["allergies"] = [
            {
                "allergen": _get(a, "allergen"),
                "reaction": _get(a, "reactionType"),
                "severity": _get(a, "severity"),
                "status": _get(a, "status"),
            }
            for a in allergies
        ]
        out["hasRecords"] = True

    return out


def _template(value: Any) -> str:
    """`${value}` in a template literal."""
    return "undefined" if value is UNDEFINED else js_str(value)


def format_prompt_context(min_context: MinimizedAiContext, knowledge_prompt_context: Any = None) -> str:
    """ClinicalAiContextBuilder.formatPromptContext(minContext, knowledgePromptContext?)"""
    unavailable = ", ".join("" if is_nullish(c) else _template(c) for c in min_context["unavailableCategories"])
    patient_block = (
        "[AUTHORIZED PATIENT CLINICAL CONTEXT]\n"
        f"Intent: {_template(min_context.get('intent', UNDEFINED))}\n"
        f"Language: {_template(min_context.get('language', UNDEFINED))}\n"
        f"Records Available: {'YES' if truthy(min_context.get('hasRecords')) else 'NO (Empty or Unavailable)'}\n"
        f"Unavailable Categories: {unavailable or 'None'}\n"
        f"Context Payload: {js_stringify(min_context, indent=2)}\n"
        "[/AUTHORIZED PATIENT CLINICAL CONTEXT]"
    )
    if not truthy(knowledge_prompt_context) or not js_trim(knowledge_prompt_context):
        return patient_block
    knowledge_block = (
        "[AUTHORIZED GENERAL MEDICAL KNOWLEDGE]\n"
        f"{js_trim(knowledge_prompt_context)}\n"
        "[/AUTHORIZED GENERAL MEDICAL KNOWLEDGE]"
    )
    return f"{patient_block}\n\n{knowledge_block}"


class ClinicalAiContextBuilder:
    """Static facade with the old class's method names."""

    build_minimized_context = staticmethod(build_minimized_context)
    format_prompt_context = staticmethod(format_prompt_context)
