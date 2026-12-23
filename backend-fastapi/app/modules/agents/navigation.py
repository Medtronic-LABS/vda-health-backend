"""Care-navigation agents (offline/safe fallbacks used when no LLM answer is produced).
Ported from src/ai/agents/{adherence,scheme,facility,referral,teleconsultation}.agent.ts.

Patient-facing text comes from agent_messages.json (exported from the old compiled agents).
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.jstext import js_strict_equal
from app.modules.agents._js import js_or, js_template, opt_prop, prop
from app.modules.agents.domain import M
from app.modules.agents.interfaces import AgentProcessRequest, AgentProcessResult


def _starts_with_hi(language: Any) -> bool:
    """`language.startsWith('hi')`: only strings have startsWith (TypeError otherwise)."""
    if not isinstance(language, str):
        raise TypeError("input.intentMetadata.language.startsWith is not a function")
    return language.startswith("hi")


# ported from src/ai/agents/adherence.agent.ts
class AdherenceAgent:
    agent_id = "adherence-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        hi = js_strict_equal(opt_prop(prop(request, "intentMetadata"), "language"), "hi")
        return {
            "agentId": self.agent_id,
            "responseType": "text",
            "content": {"hi": M["adherence_hi"]} if hi else {"en": M["adherence_en"]},
        }


# ported from src/ai/agents/scheme.agent.ts
class SchemeAgent:
    agent_id = "scheme-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        hi = _starts_with_hi(prop(prop(request, "intentMetadata"), "language"))
        unavailable = M["scheme_hi"] if hi else M["scheme_en"]
        return {
            "agentId": self.agent_id,
            "responseType": "text",
            "content": {"summary": unavailable, **({"hi": unavailable} if hi else {"en": unavailable})},
        }


# ported from src/ai/agents/facility.agent.ts
class FacilityAgent:
    agent_id = "facility-agent"
    _logger = logging.getLogger("FacilityAgent")

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        lang = js_or(opt_prop(prop(request, "intentMetadata"), "language"), "hi")
        self._logger.info(
            '[FacilityAgent] Processing query="%s" lang="%s"',
            js_template(prop(request, "inputText")),
            js_template(lang),
        )
        content = dict(M["facility_hi"]) if js_strict_equal(lang, "hi") else {"en": M["facility_en"]}
        return {"agentId": self.agent_id, "responseType": "text", "content": content}


# ported from src/ai/agents/referral.agent.ts
class ReferralAgent:
    agent_id = "referral-agent"
    _logger = logging.getLogger("ReferralAgent")

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        lang = js_or(opt_prop(prop(request, "intentMetadata"), "language"), "hi")
        self._logger.info(
            '[ReferralAgent] Processing query="%s" lang="%s"',
            js_template(prop(request, "inputText")),
            js_template(lang),
        )
        content = dict(M["referral_hi"]) if js_strict_equal(lang, "hi") else {"en": M["referral_en"]}
        return {"agentId": self.agent_id, "responseType": "text", "content": content}


# ported from src/ai/agents/teleconsultation.agent.ts
class TeleconsultationAgent:
    """A governed navigation handoff only: never books an appointment or claims a live provider."""

    agent_id = "teleconsultation-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        hi = _starts_with_hi(prop(prop(request, "intentMetadata"), "language"))
        official_url = M["tele_url"]
        parts = M["tele_hi"] if hi else M["tele_en"]
        summary = parts[0] + official_url + parts[1]
        return {
            "agentId": self.agent_id,
            "responseType": "teleconsultation",
            "content": {
                "summary": summary,
                **({"hi": summary} if hi else {"en": summary}),
                "teleconsultation": {"status": "EXTERNAL_NAVIGATION_ONLY", "officialUrl": official_url},
            },
        }
