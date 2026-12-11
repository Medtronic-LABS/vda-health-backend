"""Agent -> knowledge domain mapping. Ported from src/ai/agents/agent-knowledge-mapper.ts."""

from __future__ import annotations

from typing import Any, TypedDict

from app.modules.agents._js import js_or


class AgentDomainMapping(TypedDict):
    agentName: str
    allowedDomains: list[str]
    defaultDomain: str


_MAPPINGS: dict[str, AgentDomainMapping] = {
    "adherence-agent": {
        "agentName": "adherence-agent",
        "allowedDomains": ["medication_education", "preventive_health", "public_health"],
        "defaultDomain": "preventive_health",
    },
    "medication-agent": {
        "agentName": "medication-agent",
        "allowedDomains": ["medication", "medication_education"],
        "defaultDomain": "medication",
    },
    "lab-report-agent": {
        "agentName": "lab-report-agent",
        "allowedDomains": ["laboratory", "diagnostic_education"],
        "defaultDomain": "laboratory",
    },
    "diagnosis-agent": {
        "agentName": "diagnosis-agent",
        "allowedDomains": ["disease", "clinical_guidelines"],
        "defaultDomain": "disease",
    },
    "general-health-agent": {
        "agentName": "general-health-agent",
        "allowedDomains": ["clinical_guidelines", "preventive_health", "lifestyle", "public_health"],
        "defaultDomain": "clinical_guidelines",
    },
    "scheme-agent": {
        "agentName": "scheme-agent",
        "allowedDomains": ["government_schemes", "ayushman_bharat"],
        "defaultDomain": "government_schemes",
    },
    "facility-agent": {
        "agentName": "facility-agent",
        "allowedDomains": [
            "healthcare_facilities",
            "clinics",
            "HWC_SHC",
            "HWC_PHC",
            "PHC",
            "CHC",
            "SDH",
            "DH",
            "hospitals",
        ],
        "defaultDomain": "healthcare_facilities",
    },
    "referral-agent": {
        "agentName": "referral-agent",
        "allowedDomains": ["referral_protocols", "healthcare_facilities", "CHC", "SDH", "DH"],
        "defaultDomain": "referral_protocols",
    },
    "teleconsultation-agent": {
        "agentName": "teleconsultation-agent",
        "allowedDomains": ["telemedicine", "teleconsultation", "referral_protocols"],
        "defaultDomain": "telemedicine",
    },
}

# MAPPINGS is a plain object literal, so `MAPPINGS[key]` also finds Object.prototype members. Those are truthy
# but carry no defaultDomain/allowedDomains (see docs/known-quirks.md).
_OBJECT_PROTOTYPE_KEYS = frozenset(
    {
        "constructor", "__defineGetter__", "__defineSetter__", "hasOwnProperty", "__lookupGetter__",
        "__lookupSetter__", "isPrototypeOf", "propertyIsEnumerable", "toString", "valueOf", "__proto__",
        "toLocaleString",
    }
)  # fmt: skip


def _key(agent_name: Any) -> str:
    """(agentName || '').toLowerCase()"""
    value = js_or(agent_name, "")
    if not isinstance(value, str):
        raise TypeError("(agentName || '').toLowerCase is not a function")
    return value.lower()


class AgentKnowledgeMapper:
    MAPPINGS = _MAPPINGS

    @staticmethod
    def get_target_domain(agent_name: str | None, intent_name: str | None = None) -> str | None:
        """getTargetDomain(agentName, intentName?): None stands for undefined."""
        key = _key(agent_name)
        mapping = _MAPPINGS.get(key)
        if mapping is None:
            if key in _OBJECT_PROTOTYPE_KEYS:
                return None  # mapping.defaultDomain of a prototype member is undefined
            if intent_name == "GOVERNMENT_SCHEME_QUERY":
                return "government_schemes"
            if intent_name == "FACILITY_QUERY":
                return "healthcare_facilities"
            if intent_name == "REFERRAL_QUERY":
                return "referral_protocols"
            return None
        return mapping["defaultDomain"]

    @staticmethod
    def is_domain_permitted(agent_name: str | None, domain: str) -> bool:
        key = _key(agent_name)
        mapping = _MAPPINGS.get(key)
        if mapping is None:
            if key in _OBJECT_PROTOTYPE_KEYS:
                raise TypeError("Cannot read properties of undefined (reading 'includes')")
            return False
        return domain in mapping["allowedDomains"]
