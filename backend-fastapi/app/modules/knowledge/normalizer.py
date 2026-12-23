"""Retrieval-only query normalisation. Ported from src/knowledge/services/knowledge-query-normalizer.service.ts.

Produces a constrained retrieval query. The original patient message is kept by the caller for ClinicalContext,
history and response generation. Intents are the string values of the old `IntentType` enum.
"""

from __future__ import annotations

from typing import Any

from app.modules.knowledge.terminology import js_regex

# Values of IntentType (src/ai/intents/intent.types.ts) used here.
ADHERENCE_QUERY = "ADHERENCE_QUERY"
MEDICATION_QUERY = "MEDICATION_QUERY"
LAB_RESULT_QUERY = "LAB_RESULT_QUERY"
GOVERNMENT_SCHEME_QUERY = "GOVERNMENT_SCHEME_QUERY"
FACILITY_QUERY = "FACILITY_QUERY"
TELECONSULTATION_QUERY = "TELECONSULTATION_QUERY"
REFERRAL_QUERY = "REFERRAL_QUERY"
GENERAL_HEALTH_QUERY = "GENERAL_HEALTH_QUERY"

# "पीएमजे" is how patients shorten PM-JAY; the look-ahead keeps PMJDY (Jan Dhan) out.
PMJAY_PATTERN = js_regex(
    r"(?:ayushman|aayushman|ab[\s-]*pm[\s-]*jay|abpmj(?:ay)?|pm[\s-]*jay|jan\s*arogya|golden\s*card|vay\s*vandana|"
    r"आयुष्मान|पीएम[\s-]*जे(?:एवाई|वाई)?(?!डी)|जन\s*आरोग्य|गोल्डन\s*कार्ड|एबीपीएमजे|वय\s*वंदना)",
    "i",
)
# Hinglish "banwayein/banvana" and "card kaise bane" ask how to get the card made.
PMJAY_APPLICATION_PATTERN = js_regex(
    r"(?:apply|application|enrol+l?|registration|register|card\s*(?:creation|ban)|\bban[wv]a|"
    r"card\s+(?:kaise|kese)\s+ban|कैसे\s*(?:अप्लाई|आवेदन|बनवाएं|बनवाएँ|बनेगा)|आवेदन|पंजीकरण|कार्ड\s*(?:बन|बनवा|कैसे))",
    "i",
)
_KEEP_VERBATIM = js_regex(r"\b(?:not|no|without|never|nahi|nahin|nhi|nai)\b|नहीं|नही|मत|\d", "u")
_HIMCARE_OR_HIMACHAL = js_regex(r"himcare|himachal", "i")

# extractLocation: first match wins, in the old order. Plain substring patterns, no flags (input is lower-cased).
_DISTRICTS: list[tuple[str, str, str]] = [
    ("mandi|मंडी", "Mandi", "HIMACHAL_PRADESH"),
    ("kangra|कांगड़ा|कांगरा", "Kangra", "HIMACHAL_PRADESH"),
    ("solan|सोलन", "Solan", "HIMACHAL_PRADESH"),
    ("una|ऊना", "Una", "HIMACHAL_PRADESH"),
    ("shimla|शिमला", "Shimla", "HIMACHAL_PRADESH"),
    ("kullu|कुल्लू", "Kullu", "HIMACHAL_PRADESH"),
    ("hamirpur|हमीरपुर", "Hamirpur", "HIMACHAL_PRADESH"),
    ("bilaspur|बिलासपुर", "Bilaspur", "HIMACHAL_PRADESH"),
    ("sirmaur|सिरमौर", "Sirmaur", "HIMACHAL_PRADESH"),
    ("chamba|चंबा", "Chamba", "HIMACHAL_PRADESH"),
    ("faridabad|फरीदाबाद", "FARIDABAD", "HARYANA"),
    ("gurugram|gurgaon|गुरुग्राम|गुड़गांव", "GURUGRAM", "HARYANA"),
    (r"west\s+delhi|पश्चिम\s+दिल्ली", "West Delhi", "Delhi"),
    (r"new\s+delhi|नई\s+दिल्ली", "New Delhi", "Delhi"),
]
_DISTRICT_PATTERNS = [(js_regex(src), district, state) for src, district, state in _DISTRICTS]
_STATES = [
    (js_regex("himachal|हिमाचल"), "HIMACHAL_PRADESH"),
    (js_regex("haryana|हरियाणा"), "HARYANA"),
    (js_regex("delhi|दिल्ली"), "Delhi"),
]

_SCHEME_HIMCARE = js_regex(r"himcare|हिमकेयर|हिम\s*केयर")
_SCHEME_DOCUMENTS = js_regex(r"document|kagaz|दस्तावेज|दस्तावेज़|कागज")
_SCHEME_ELIGIBLE = js_regex(r"eligible|eligibility|patrata|पात्र")
_SCHEME_PMBJP = js_regex(r"\b(?:pmbjp|jan\s*aushadhi|janaushadhi)\b|जन\s*औषधि|पीएमबीजेपी", "i")
_SCHEME_EVERY_HOSPITAL = js_regex(
    r"\b(?:every\s+hospital|all\s+hospitals?|any\s+hospital|har\s+hospital|sabhi\s+hospital|kisi\s+bhi\s+hospital)\b|"
    r"हर\s+अस्पताल|सभी\s+अस्पताल|किसी\s+भी\s+अस्पताल",
    "iu",
)
_SCHEME_SURGERY = js_regex(
    r"(?:operation|surgery|hospitali[sz](?:ation|ed)|admit|admission|ऑपरेशन|सर्जरी|अस्पताल\s*में\s*भर्ती)", "i"
)
_SCHEME_HIMACHAL = js_regex(r"himachal|हिमाचल")
_SCHEME_DOCUMENT_ONLY = js_regex(r"document|दस्तावेज")
_SCHEME_ELIGIBLE_ONLY = js_regex(r"eligible|eligibility|पात्र")


# ported from src/knowledge/services/knowledge-query-normalizer.service.ts
class KnowledgeQueryNormalizerService:
    def normalize(
        self, patient_query: str, language: str, intent: str, explicit_state: str | None = None
    ) -> dict[str, Any]:
        """Returns {query, category?, maxResults?, state, district, normalized}; state/district None = undefined."""
        lower = patient_query.lower()
        location = self._extract_location(lower)
        effective_state = location.get("state") or explicit_state
        # These clinical questions can contain exact medicine names, values, units, and negation. Scheme and
        # facility navigation queries must still normalise to English so "5 लाख" or "नहीं" match governed chunks.
        if intent in (MEDICATION_QUERY, LAB_RESULT_QUERY, ADHERENCE_QUERY) or (
            intent != GOVERNMENT_SCHEME_QUERY and intent != FACILITY_QUERY and _KEEP_VERBATIM.search(patient_query)
        ):
            return {
                "query": patient_query,
                "state": effective_state,
                "district": location.get("district"),
                "normalized": False,
            }
        needs_normalization = (
            intent == GOVERNMENT_SCHEME_QUERY
            or language == "hi"
            or language == "hi-Latn"
            or bool(_HIMCARE_OR_HIMACHAL.search(lower))
        )
        if not needs_normalization and not location.get("state") and not location.get("district"):
            return {
                "query": patient_query,
                "state": effective_state,
                "district": location.get("district"),
                "normalized": False,
            }

        scheme_query = self._normalize_scheme_query(lower, effective_state)
        district = location.get("district")
        by_intent: dict[str, str] = {
            ADHERENCE_QUERY: "I forget to take my medicines regularly medication adherence",
            GOVERNMENT_SCHEME_QUERY: scheme_query,
            TELECONSULTATION_QUERY: "talk to a doctor online teleconsultation service",
            FACILITY_QUERY: f"PM-JAY empanelled hospitals in {district}"
            if district
            else "PM-JAY empanelled hospital facility",
            LAB_RESULT_QUERY: "HbA1c meaning average blood sugar",
            MEDICATION_QUERY: "medicine medication information",
            REFERRAL_QUERY: "clinical referral pathway hospital referral",
        }
        pmjay_application = (
            intent == GOVERNMENT_SCHEME_QUERY
            and bool(PMJAY_PATTERN.search(lower))
            and bool(PMJAY_APPLICATION_PATTERN.search(lower))
        )
        result: dict[str, Any] = {"query": by_intent.get(intent) or patient_query}
        if pmjay_application:
            result["category"] = "pmjay_operations"
            result["maxResults"] = 4
        result["state"] = effective_state
        result["district"] = district
        result["normalized"] = intent in by_intent
        return result

    def _extract_location(self, lower: str) -> dict[str, str]:
        district: str | None = None
        state: str | None = None
        for rx, d, s in _DISTRICT_PATTERNS:
            if rx.search(lower):
                district, state = d, s
                break
        if not state:
            for rx, s in _STATES:
                if rx.search(lower):
                    state = s
                    break
        out: dict[str, str] = {}
        if district:
            out["district"] = district
        if state:
            out["state"] = state
        return out

    def _normalize_scheme_query(self, lower: str, state: str | None = None) -> str:
        """Converts common Hindi/Hinglish scheme terms into a retrieval-only English representation."""
        if _SCHEME_HIMCARE.search(lower):
            if _SCHEME_DOCUMENTS.search(lower):
                return (
                    "HIMCARE required documents BPL certificate MNREGA job card disability certificate "
                    "employment category certificate"
                )
            if _SCHEME_ELIGIBLE.search(lower):
                return "HIMCARE eligibility criteria required documents official verification"
            return "HIMCARE benefits coverage eligibility enrollment"

        if _SCHEME_PMBJP.search(lower):
            return "Pradhan Mantri Bhartiya Janaushadhi Pariyojana PMBJP generic medicines Jan Aushadhi Kendra benefits"

        if PMJAY_PATTERN.search(lower):
            if PMJAY_APPLICATION_PATTERN.search(lower):
                return (
                    "AB PM-JAY Beneficiary Identification System BIS eligibility database Ayushman card "
                    "Common Service Centre CSC PMAM"
                )
            if _SCHEME_EVERY_HOSPITAL.search(lower):
                return "Ayushman Bharat PM-JAY empanelled hospitals public and private hospitals coverage eligibility"
            if _SCHEME_DOCUMENTS.search(lower):
                return "Ayushman Bharat PM-JAY eligibility required documents beneficiary identification"
            if _SCHEME_ELIGIBLE.search(lower):
                return "Ayushman Bharat PM-JAY eligibility criteria required documents official verification"
            return "Ayushman Bharat PM-JAY benefits coverage cashless hospitalization"

        # A surgery/hospitalisation question needs coverage evidence rather than a broad scheme inventory.
        if _SCHEME_SURGERY.search(lower):
            return "Ayushman Bharat PM-JAY government health scheme surgery hospitalization coverage eligibility"

        # Generic state scheme query (e.g. "mere state me konsi yojnay hai").
        if state == "HIMACHAL_PRADESH" or _SCHEME_HIMACHAL.search(lower):
            return (
                "Himachal Pradesh state healthcare schemes HIMCARE Ayushman Bharat PM-JAY coverage benefits eligibility"
            )

        if _SCHEME_DOCUMENT_ONLY.search(lower):
            return "Ayushman Bharat PM-JAY eligibility required documents beneficiary identification"
        if _SCHEME_ELIGIBLE_ONLY.search(lower):
            return "Ayushman Bharat PM-JAY eligibility criteria required documents official verification"

        return "Government healthcare schemes Ayushman Bharat PM-JAY HIMCARE state health coverage benefits eligibility"


knowledge_query_normalizer = KnowledgeQueryNormalizerService()
