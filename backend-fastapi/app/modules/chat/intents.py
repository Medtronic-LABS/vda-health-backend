"""Intent classification. Ported from:
  src/ai/intents/intent.types.ts, intent-classifier.service.ts
  src/ai/context/semantic-context-planner.service.ts
  src/abdm/mappers/intent-to-record-category.mapper.ts
  src/ai/providers/gemini/gemini.provider.ts            classify() + parseRequirements()
  src/ai/providers/development/development-ai.provider.ts classify()
  src/ai/providers/sarvam/sarvam.provider.ts            detectLanguage() (ILanguageProvider)
  src/ai/providers/development/development-language.provider.ts

Requirement objects keep only the keys the TS objects would serialise (undefined values are omitted).
"""

from __future__ import annotations

import logging
import math
from enum import StrEnum
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.jsjson import UNDEFINED
from app.core.jsregex import js_test
from app.core.jstext import js_trim
from app.integrations.ai import DevelopmentAiProvider, GeminiProvider, GenerateOptions, ai_provider
from app.integrations.cassette import http_client
from app.integrations.gemini_prompts import CLASSIFY_PARTS
from app.modules.audit.service import log_event
from app.modules.knowledge.terminology import TerminologyResolverService

logger = logging.getLogger("IntentClassifierService")


class AuthorityCategory(StrEnum):
    MEDICATION_ADHERENCE = "MEDICATION_ADHERENCE"
    FACILITY_NAVIGATION = "FACILITY_NAVIGATION"
    SCHEME_ENTITLEMENT = "SCHEME_ENTITLEMENT"
    CLINICAL_QUESTION = "CLINICAL_QUESTION"
    POSSIBLE_EMERGENCY = "POSSIBLE_EMERGENCY"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    UNCERTAIN = "UNCERTAIN"


class IntentType(StrEnum):
    ADHERENCE_QUERY = "ADHERENCE_QUERY"
    MEDICATION_QUERY = "MEDICATION_QUERY"
    PRESCRIPTION_QUERY = "PRESCRIPTION_QUERY"
    LAB_RESULT_QUERY = "LAB_RESULT_QUERY"
    DIAGNOSIS_QUERY = "DIAGNOSIS_QUERY"
    ALLERGY_QUERY = "ALLERGY_QUERY"
    GENERAL_HEALTH_QUERY = "GENERAL_HEALTH_QUERY"
    GOVERNMENT_SCHEME_QUERY = "GOVERNMENT_SCHEME_QUERY"
    FACILITY_QUERY = "FACILITY_QUERY"
    TELECONSULTATION_QUERY = "TELECONSULTATION_QUERY"
    REFERRAL_QUERY = "REFERRAL_QUERY"
    GREETING = "GREETING"
    CLARIFICATION = "CLARIFICATION"
    UNKNOWN = "UNKNOWN"


INTENTS = [i.value for i in IntentType]
AUTHORITIES = [a.value for a in AuthorityCategory]
HEALTH_RECORD_CATEGORIES = [
    "MEDICATION", "PRESCRIPTION", "DIAGNOSIS", "LAB_REPORT", "INVESTIGATION", "ALLERGY", "CARE_PLAN",
]  # fmt: skip
SCHEME_INFO_TYPES = [
    "SCHEME_OVERVIEW", "SCHEME_AVAILABILITY", "SCHEME_ELIGIBILITY", "SCHEME_DOCUMENTS", "SCHEME_APPLICATION",
    "SCHEME_BENEFITS", "SCHEME_FACILITY", "SCHEME_COMPARISON", "SCHEME_UNKNOWN",
]  # fmt: skip
RESPONSE_REQUIREMENTS = [
    "GROUNDED_GUIDANCE", "ALL_RECORD_ITEMS", "VALUE_AND_UNCERTAINTY", "CARE_PLAN_ITEMS",
    "PRESCRIPTION_DOCUMENT_CONTEXT",
]  # fmt: skip

# IntentToRecordCategoryMapper
RECORD_CATEGORY_MAPPING: dict[str, list[str]] = {
    "ADHERENCE_QUERY": ["MEDICATION"],
    "MEDICATION_QUERY": ["MEDICATION", "PRESCRIPTION"],
    "PRESCRIPTION_QUERY": ["PRESCRIPTION", "MEDICATION"],
    "LAB_RESULT_QUERY": ["LAB_REPORT", "INVESTIGATION"],
    "DIAGNOSIS_QUERY": ["DIAGNOSIS"],
    "ALLERGY_QUERY": ["ALLERGY"],
    "GENERAL_HEALTH_QUERY": [],
    "UNKNOWN": [],
}

# SemanticContextPlannerService defaults
PLANNER_DEFAULTS: dict[str, list[str]] = {
    "ADHERENCE_QUERY": ["MEDICATION"],
    "MEDICATION_QUERY": ["MEDICATION"],
    "PRESCRIPTION_QUERY": ["PRESCRIPTION"],
    "LAB_RESULT_QUERY": ["LAB_REPORT", "INVESTIGATION"],
    "DIAGNOSIS_QUERY": ["DIAGNOSIS"],
    "ALLERGY_QUERY": ["ALLERGY"],
}


def plan_context(
    intent: str,
    requested_categories: list[str] | None = None,
    knowledge_required: bool | None = None,
    response_requirements: list[str] | None = None,
    scheme_information_type: str | None = None,
) -> dict[str, Any]:
    supplied = [c for c in (requested_categories or []) if c in HEALTH_RECORD_CATEGORIES]
    categories = list(dict.fromkeys(supplied if supplied else PLANNER_DEFAULTS.get(intent, [])))[:4]
    reqs = [r for r in (response_requirements or []) if r in RESPONSE_REQUIREMENTS][:3]
    sit = (
        scheme_information_type
        if intent == "GOVERNMENT_SCHEME_QUERY" and (scheme_information_type or "") in SCHEME_INFO_TYPES
        else None
    )
    return {
        "categories": categories,
        "knowledgeRequired": knowledge_required is True
        or intent in ("GENERAL_HEALTH_QUERY", "GOVERNMENT_SCHEME_QUERY"),
        "responseRequirements": reqs,
        "schemeInformationType": sit,
    }


# ---- language providers (ILanguageProvider) -------------------------------------------------------------


def _rule_language(text: str) -> str:
    has_devanagari = js_test(r"[ऀ-ॿ]", "", text)
    return (
        "hi"
        if has_devanagari or js_test(r"\b(namaste|kya|kaun|dawai|meri|kab|hai|ho|main|dawa)\b", "i", text)
        else "en"
    )


async def detect_language(text: str) -> str:
    """Sarvam when enabled with a key (falls back to the rule on any error), else the development rule."""
    settings = get_settings()
    key = settings.sarvam_api_key
    if not (settings.sarvam_enabled and key):
        return _rule_language(text)
    try:
        try:
            res = await http_client().post(
                "https://api.sarvam.ai/language-detection",
                json={"input": text},
                headers={"Content-Type": "application/json", "api-subscription-key": key},
                timeout=settings.sarvam_timeout_ms / 1000,
            )
        except httpx.TimeoutException:
            raise RuntimeError("This operation was aborted") from None
        if res.status_code < 200 or res.status_code >= 300:
            raise RuntimeError(f"Sarvam API status {res.status_code}")
        code = res.json().get("language_code")
        return code if isinstance(code, str) and code else _rule_language(text)
    except Exception as err:  # the old provider falls back on every error
        logger.warning("Sarvam language detection failed, falling back to rule engine: %s", err)
        return _rule_language(text)


# ---- provider classify() ------------------------------------------------------------------------------------


def parse_requirements(value: Any) -> dict[str, Any] | None:
    """GeminiProvider.parseRequirements: only validated, bounded values survive (undefined keys omitted)."""
    if not isinstance(value, dict):
        return None
    raw = value

    def string_value(key: str) -> str | None:
        v = raw.get(key)
        return js_trim(v)[:120] if isinstance(v, str) and js_trim(v) else None

    out: dict[str, Any] = {}

    def put(key: str, v: Any) -> None:
        if v is not None:
            out[key] = v

    facility_type = (string_value("facilityType") or "").upper() or None
    cost = (string_value("costPreference") or "").upper() or None
    iphs = (string_value("iphsLevel") or "").upper() or None
    referral = (string_value("referralLevel") or "").upper() or None
    sit = string_value("schemeInformationType")
    put("state", string_value("state"))
    put("district", string_value("district"))
    put("facilityType", facility_type if facility_type in ("PUBLIC", "PRIVATE") else None)
    put("costPreference", cost if cost == "LOW_COST" else None)
    put("iphsLevel", iphs if iphs in ("HWC_SHC", "HWC_PHC", "CHC", "SDH", "DH") else None)
    put("referralLevel", referral if referral in ("PRIMARY", "SECONDARY", "DISTRICT") else None)
    put("scheme", string_value("scheme"))
    put("service", string_value("service"))
    if isinstance(raw.get("serviceAliases"), list):
        aliases = [js_trim(e)[:120] for e in raw["serviceAliases"] if isinstance(e, str)]
        out["serviceAliases"] = [a for a in aliases if a][:5]
    if isinstance(raw.get("recordCategories"), list):
        out["recordCategories"] = [e for e in raw["recordCategories"] if isinstance(e, str)][:4]
    if isinstance(raw.get("knowledgeRequired"), bool):
        out["knowledgeRequired"] = raw["knowledgeRequired"]
    if isinstance(raw.get("responseRequirements"), list):
        out["responseRequirements"] = [e for e in raw["responseRequirements"] if isinstance(e, str)][:3]
    put("schemeInformationType", sit if sit in SCHEME_INFO_TYPES else None)
    return out


async def gemini_classify(
    provider: GeminiProvider, text: str, candidates: list[str], correlation_id: str | None, context: str | None
) -> dict[str, Any]:
    prompt = (
        CLASSIFY_PARTS[0]
        + ", ".join(candidates)
        + CLASSIFY_PARTS[1]
        + (context or "(none)")
        + CLASSIFY_PARTS[2]
        + text
        + CLASSIFY_PARTS[3]
    )
    result = await provider.generate(
        prompt, GenerateOptions(response_format="json", temperature=0.0, correlation_id=correlation_id)
    )
    parsed = result.json or {}
    category = parsed.get("category") or (candidates[0] if candidates else None) or "UNKNOWN"
    confidence = (
        parsed["confidence"]
        if isinstance(parsed.get("confidence"), int | float) and not isinstance(parsed.get("confidence"), bool)
        else 0.8
    )
    out: dict[str, Any] = {
        "category": category,
        "authorityCategory": parsed.get("authorityCategory")
        if parsed.get("authorityCategory") in AUTHORITIES
        else None,
        "confidence": confidence,
        "explanation": parsed.get("explanation") or "Gemini classification",
        "requirements": parse_requirements(parsed.get("requirements")),
        "language": parsed.get("language") if parsed.get("language") in ("hi", "en") else None,
        "usage": result.usage,
        "provider": "gemini",
    }
    return out


def development_classify(text: str, candidates: list[str]) -> dict[str, Any]:
    """DevelopmentAiProvider.classify: deterministic rules (offline mode only)."""
    selected = candidates[0] if candidates else "UNKNOWN"
    lower = text.lower()
    clinical_action = js_test(
        r"(?:miss(?:ed)?|forgot|भूल|छूट).{0,40}(?:take|ले|लूं|लूँ|skip|double|दो|दोगुनी)|(?:stop|start|increase|decrease|"
        r"double|band|बंद|बढ़ा|घटा).{0,30}(?:medicine|medication|dose|tablet|दवा|गोली|खुराक)",
        "i",
        lower,
    )

    def find(part: str) -> str:
        return next((c for c in candidates if part in c), selected)

    if "दवाई" in lower or "medication" in lower or "medicine" in lower:
        selected = find("MEDICATION")
    elif "रिपोर्ट" in lower or "lab" in lower or "blood" in lower:
        selected = find("LAB")
    elif "बीमारी" in lower or "diagnosis" in lower or "रोग" in lower:
        selected = find("DIAGNOSIS")
    elif "एलर्जी" in lower or "एलर्गी" in lower or "allergy" in lower:
        selected = find("ALLERGY")
    elif (
        "hospital" in lower
        or "facility" in lower
        or "अस्पताल" in lower
        or js_test(r"\b(?:phc|chc|sdh|dh|shc|hwc)\b", "", lower)
    ):
        selected = find("FACILITY")
    elif "नमस्ते" in lower or "hello" in lower or "hi" in lower:
        selected = find("GREETING")
    iphs = (
        "HWC_SHC" if js_test(r"\b(?:shc|hwc|uhwc)\b", "", lower)
        else "HWC_PHC" if js_test(r"\b(?:phc|uphc)\b", "", lower)
        else "CHC" if js_test(r"\bchc\b", "", lower)
        else "SDH" if js_test(r"\bsdh\b", "", lower)
        else "DH" if js_test(r"\b(?:dh|district hospital)\b", "", lower)
        else None
    )  # fmt: skip
    if clinical_action or any(p in selected for p in ("LAB", "DIAGNOSIS", "ALLERGY", "GENERAL_HEALTH")):
        authority = "CLINICAL_QUESTION"
    elif any(p in selected for p in ("FACILITY", "REFERRAL", "TELECONSULTATION")):
        authority = "FACILITY_NAVIGATION"
    elif "SCHEME" in selected:
        authority = "SCHEME_ENTITLEMENT"
    elif any(p in selected for p in ("MEDICATION", "PRESCRIPTION", "ADHERENCE")):
        authority = "MEDICATION_ADHERENCE"
    elif "GREETING" in selected:
        authority = "OUT_OF_SCOPE"
    else:
        authority = "UNCERTAIN"
    requirements: dict[str, Any] | None = None
    if "FACILITY" in selected:
        requirements = {}
        if js_test(r"\b(?:government|public|सरकारी)\b", "", lower):
            requirements["facilityType"] = "PUBLIC"
        if js_test(
            r"\b(?:low\s*cost|affordable|free|cheap|less\s*(?:money|cost|expense)|kam\s*(?:paise|paiso|kharch)|sasta)\b"
            r"|कम\s*(?:पैसे|पैसो|खर्च)|सस्ता|कम\s*खर्च",
            "i",
            lower,
        ):
            requirements["costPreference"] = "LOW_COST"
        if iphs:
            requirements["iphsLevel"] = iphs
    return {
        "category": selected,
        "authorityCategory": authority,
        "confidence": 0.95,
        "explanation": "Deterministic rule-based classification in development AI provider",
        "requirements": requirements,
        "language": None,
        "usage": None,
        "provider": "development",
    }


async def provider_classify(
    text: str, candidates: list[str], correlation_id: str | None, context: str | None
) -> dict[str, Any]:
    provider = ai_provider()
    if isinstance(provider, DevelopmentAiProvider):
        return development_classify(text, candidates)
    assert isinstance(provider, GeminiProvider)
    return await gemini_classify(provider, text, candidates, correlation_id, context)


# ---- IntentClassifierService --------------------------------------------------------------------------------

DIAGNOSTIC_SERVICES: list[dict[str, Any]] = [
    {"pattern": (r"x[\s-]*ray|radiograph|एक्स[\s-]*रे", "i"), "service": "X-ray", "imaging": True},
    {"pattern": (r"ultrasound|usg|sonography|अल्ट्रासाउंड|सोनोग्राफी", "i"), "service": "Ultrasound", "imaging": True},
    {
        "pattern": (r"\b(?:e\.?c\.?g\.?|electrocardiogram|electrocardiography)\b|ई\s*सी\s*जी", "i"),
        "service": "ECG",
        "aliases": ["Electrocardiogram", "Electrocardiography"],
        "imaging": True,
    },
    {"pattern": (r"\bmri\b|एमआरआई|एम\s+आर\s+आई", "i"), "service": "MRI", "imaging": True},
    {"pattern": (r"\bct\s*scan\b|सीटी\s*स्कैन", "i"), "service": "CT scan", "imaging": True},
    {"pattern": (r"hba1c|glycosylated", "i"), "service": "HbA1c"},
    {"pattern": (r"cbc|complete blood count", "i"), "service": "CBC"},
    {"pattern": (r"blood glucose|blood sugar|sugar test", "i"), "service": "Blood glucose"},
    {"pattern": (r"blood test|blood", "i"), "service": "Blood test"},
]
GENERIC_PLACE_SERVICE = (
    r"^(?:(?:abdm|ab|pm-?jay|sarkari|government|govt|nearby|nearest|najdiki|paas|nazdeeki)\s+)*(?:hospitals?|aspatal|"
    r"अस्पताल|clinics?|health\s*(?:centres?|centers?|facilit(?:y|ies)))$"
)
LOW_COST = (
    r"\b(?:low\s*cost|affordable|free|cheap|less\s*(?:money|cost|expense)|kam\s*(?:paise|paiso|kharch)|sasta)\b"
    r"|कम\s*(?:पैसे|पैसो|खर्च)|सस्ता|कम\s*खर्च"
)
UNIVERSAL_HOSPITAL = (
    r"\b(?:every\s+hospital|all\s+hospitals?|any\s+hospital|har\s+hospital|sabhi\s+hospital|kisi\s+bhi\s+hospital)\b"
    r"|हर\s+अस्पताल|सभी\s+अस्पताल|किसी\s+भी\s+अस्पताल"
)


def _matches(service: dict[str, Any], text: str) -> bool:
    pattern, flags = service["pattern"]
    return js_test(pattern, flags, text)


def fallback_authority(intent: str) -> str:
    if intent in ("ADHERENCE_QUERY", "MEDICATION_QUERY", "PRESCRIPTION_QUERY"):
        return "MEDICATION_ADHERENCE"
    if intent in ("FACILITY_QUERY", "REFERRAL_QUERY", "TELECONSULTATION_QUERY"):
        return "FACILITY_NAVIGATION"
    if intent == "GOVERNMENT_SCHEME_QUERY":
        return "SCHEME_ENTITLEMENT"
    if intent in ("LAB_RESULT_QUERY", "DIAGNOSIS_QUERY", "ALLERGY_QUERY", "GENERAL_HEALTH_QUERY"):
        return "CLINICAL_QUESTION"
    if intent in ("CLARIFICATION", "UNKNOWN"):
        return "UNCERTAIN"
    return "OUT_OF_SCOPE"


def build_metadata(intent: str, authority: str, confidence: float, language: str, classified_by: str) -> dict[str, Any]:
    categories = RECORD_CATEGORY_MAPPING.get(intent, [])
    sensitivity = (
        "HIGH" if intent in ("ADHERENCE_QUERY", "MEDICATION_QUERY", "PRESCRIPTION_QUERY", "DIAGNOSIS_QUERY")
        else "MEDIUM" if intent in ("LAB_RESULT_QUERY", "ALLERGY_QUERY")
        else "LOW"
    )  # fmt: skip
    return {
        "intent": intent,
        "authorityCategory": authority,
        "confidence": confidence,
        "language": language,
        "requiresClinicalContext": len(categories) > 0,
        "requiredRecordCategories": list(categories),
        "safetySensitivity": sensitivity,
        "classifiedBy": classified_by,
    }


class IntentClassifierService:
    def __init__(self) -> None:
        self.terminology = TerminologyResolverService()

    async def classify_intent(
        self,
        text: str,
        language: str | None = None,
        correlation_id: str | None = None,
        conversation_context: str | None = None,
    ) -> dict[str, Any]:
        """Returns IntentMetadata; Gemini's reported usage is attached as the non-serialised `_usage` key."""
        corr = correlation_id or "unknown"
        detected = language or await detect_language(text)
        logger.info(
            "[IntentClassifier] Stage 2 AI Classification invoked correlationId=%s inputLength=%s", corr, len(text)
        )
        category, confidence, authority = "UNKNOWN", 0.5, "UNCERTAIN"
        requirements: dict[str, Any] | None = None
        semantic_language: str | None = None
        knowledge_required: bool | None = None
        response_requirements: list[str] | None = None
        scheme_info: str | None = None
        usage: Any = None
        try:
            result = await provider_classify(text, INTENTS, corr, conversation_context)
            usage = result.get("usage")
            if result["category"] in INTENTS:
                category = result["category"]
                confidence = result["confidence"]
                requirements = result.get("requirements")
                semantic_language = result.get("language")
                knowledge_required = (requirements or {}).get("knowledgeRequired")
                response_requirements = (requirements or {}).get("responseRequirements")
                scheme_info = (requirements or {}).get("schemeInformationType")
                authority = result.get("authorityCategory") or fallback_authority(category)
            if category in ("FACILITY_QUERY", "REFERRAL_QUERY"):
                if requirements is None:
                    requirements = {}
                if requirements.get("service") and js_test(
                    GENERIC_PLACE_SERVICE, "i", js_trim(requirements["service"])
                ):
                    requirements.pop("service", None)
                if requirements.get("scheme") and js_test(r"^abdm$", "i", js_trim(requirements["scheme"])):
                    requirements.pop("scheme", None)
                if not requirements.get("service"):
                    detected_svc = next((d for d in DIAGNOSTIC_SERVICES if _matches(d, text)), None)
                    if detected_svc:
                        requirements["service"] = detected_svc["service"]
                        if detected_svc.get("aliases"):
                            requirements["serviceAliases"] = detected_svc["aliases"]
                if js_test(r"x[\s-]*ray|radiograph|एक्स[\s-]*रे", "i", text):
                    requirements["service"] = "X-ray"
                if not requirements.get("costPreference") and js_test(LOW_COST, "i", text):
                    requirements["costPreference"] = "LOW_COST"
        except Exception as err:  # classification failure -> UNKNOWN, as before
            logger.warning("AI intent classification failed; returning UNKNOWN: %s", err)
        named = next((d for d in DIAGNOSTIC_SERVICES if d.get("imaging") and _matches(d, text)), None)
        if named and (category in ("UNKNOWN", "CLARIFICATION") or authority == "UNCERTAIN" or _lt(confidence, 0.65)):
            category, authority = "FACILITY_QUERY", "FACILITY_NAVIGATION"
            confidence = _js_max(confidence, 0.8)
            requirements = {**(requirements or {}), "service": named["service"]}
            if named.get("aliases"):
                requirements["serviceAliases"] = named["aliases"]
        canonical = self.terminology.resolve_canonical_scheme(text)
        universal = bool(canonical) and js_test(UNIVERSAL_HOSPITAL, "iu", text)
        if (
            canonical
            and self.terminology.is_direct_scheme_query(text)
            and (
                universal
                or category in ("UNKNOWN", "CLARIFICATION", "GENERAL_HEALTH_QUERY")
                or authority in ("UNCERTAIN", "OUT_OF_SCOPE")
            )
        ):
            category, authority = "GOVERNMENT_SCHEME_QUERY", "SCHEME_ENTITLEMENT"
            confidence = _js_max(confidence, 0.92)
            knowledge_required = True
        if category == "GOVERNMENT_SCHEME_QUERY":
            if requirements is None:
                requirements = {}
            resolved = self.terminology.normalize_scheme_lookup_query(requirements.get("scheme"), text)
            if resolved:
                requirements["scheme"] = resolved
            scheme_info = self.terminology.resolve_scheme_information_type(text, scheme_info, canonical)
            if scheme_info is None:  # assigning undefined: the key is not serialised
                requirements.pop("schemeInformationType", None)
            else:
                requirements["schemeInformationType"] = scheme_info
            knowledge_required = True
        metadata = build_metadata(
            category, authority, confidence, language or semantic_language or detected, "AI_MODEL"
        )
        allows = authority in ("MEDICATION_ADHERENCE", "FACILITY_NAVIGATION", "SCHEME_ENTITLEMENT")
        metadata["requirements"] = requirements if allows and requirements is not None else UNDEFINED
        plan = plan_context(
            category,
            (requirements or {}).get("recordCategories") if allows else None,
            knowledge_required if allows else False,
            response_requirements if allows else None,
            scheme_info if allows else None,
        )
        metadata["requiredRecordCategories"] = plan["categories"] if allows else []
        metadata["requiresClinicalContext"] = allows and len(plan["categories"]) > 0
        metadata["knowledgeRequired"] = allows and plan["knowledgeRequired"]
        metadata["responseRequirements"] = plan["responseRequirements"] if allows else []
        sit = plan["schemeInformationType"] if allows else None
        metadata["schemeInformationType"] = sit if sit is not None else UNDEFINED
        if usage:
            metadata["_usage"] = usage  # Object.defineProperty(..., enumerable: false): never serialised
        from app.core.db import sessionmaker

        async with sessionmaker()() as db:
            await log_event(
                db,
                tenant_id="00000000-0000-0000-0000-000000000000",
                subject_abha_ref="system-intent-classification",
                acting_principal="intent-classifier-service",
                correlation_id=corr,
                action="ai_intent_classified",
                entity_name="intent",
                entity_id=category,
                details={
                    "intent": category,
                    "authorityCategory": authority,
                    "confidence": confidence,
                    "classifiedBy": "AI_MODEL",
                    "language": detected,
                },
            )
        return metadata


def _lt(a: Any, b: float) -> bool:
    try:
        return bool(a < b)
    except TypeError:
        return False


def _js_max(a: Any, b: float) -> float:
    """Math.max: NaN wins; non-numbers coerce (a model may return a string confidence)."""
    if isinstance(a, bool) or not isinstance(a, int | float):
        return math.nan
    if math.isnan(a):
        return a
    return max(a, b)
