"""Agent registry and intent router. Ported from src/agents/agent-registry.service.ts and
src/agents/agent-router.service.ts (AgentsModule provides all eleven agents)."""

from __future__ import annotations

import logging

from app.modules.agents.domain import (
    AllergyAgent,
    DiagnosisAgent,
    GeneralHealthAgent,
    GreetingAgent,
    LabReportAgent,
    MedicationAgent,
)
from app.modules.agents.interfaces import IAgent
from app.modules.agents.navigation import (
    AdherenceAgent,
    FacilityAgent,
    ReferralAgent,
    SchemeAgent,
    TeleconsultationAgent,
)
from app.modules.chat.intents import IntentType


# ported from src/agents/agent-registry.service.ts
class AgentRegistryService:
    _logger = logging.getLogger("AgentRegistryService")

    def __init__(
        self,
        medication_agent: IAgent | None = None,
        lab_report_agent: IAgent | None = None,
        diagnosis_agent: IAgent | None = None,
        allergy_agent: IAgent | None = None,
        general_health_agent: IAgent | None = None,
        greeting_agent: IAgent | None = None,
        scheme_agent: IAgent | None = None,
        facility_agent: IAgent | None = None,
        referral_agent: IAgent | None = None,
        adherence_agent: IAgent | None = None,
        teleconsultation_agent: IAgent | None = None,
    ) -> None:
        self._ordered: list[IAgent | None] = [
            medication_agent, lab_report_agent, diagnosis_agent, allergy_agent, general_health_agent,
            greeting_agent, scheme_agent, facility_agent, referral_agent, adherence_agent, teleconsultation_agent,
        ]  # fmt: skip
        self._general_health_agent = general_health_agent
        self._greeting_agent = greeting_agent
        self._agents: dict[str, IAgent] = {}

    @classmethod
    def with_all_agents(cls) -> AgentRegistryService:
        """The registry as AgentsModule wires it (every agent provided), after onModuleInit."""
        registry = cls(
            MedicationAgent(), LabReportAgent(), DiagnosisAgent(), AllergyAgent(), GeneralHealthAgent(),
            GreetingAgent(), SchemeAgent(), FacilityAgent(), ReferralAgent(), AdherenceAgent(),
            TeleconsultationAgent(),
        )  # fmt: skip
        registry.on_module_init()
        return registry

    def on_module_init(self) -> None:
        for agent in self._ordered:
            if agent:
                self.register_agent(agent)

    def register_agent(self, agent: IAgent | None) -> None:
        if agent and agent.agent_id:
            self._agents[agent.agent_id] = agent
            self._logger.info("Registered agent: %s", agent.agent_id)

    def get_agent(self, agent_id: str) -> IAgent | None:
        """getAgent: falls back to the general-health agent (or greeting agent); None only if neither exists."""
        if len(self._agents) == 0:
            self.on_module_init()
        agent = self._agents.get(agent_id)
        if not agent:
            self._logger.warning("Agent %s not found, falling back to general-health-agent", agent_id)
            return self._general_health_agent or self._greeting_agent
        return agent


_INTENT_AGENT: dict[str, str] = {
    IntentType.ADHERENCE_QUERY: "adherence-agent",
    IntentType.MEDICATION_QUERY: "medication-agent",
    IntentType.PRESCRIPTION_QUERY: "medication-agent",
    IntentType.LAB_RESULT_QUERY: "lab-report-agent",
    IntentType.DIAGNOSIS_QUERY: "diagnosis-agent",
    IntentType.ALLERGY_QUERY: "allergy-agent",
    IntentType.GOVERNMENT_SCHEME_QUERY: "scheme-agent",
    IntentType.FACILITY_QUERY: "facility-agent",
    IntentType.TELECONSULTATION_QUERY: "teleconsultation-agent",
    IntentType.REFERRAL_QUERY: "referral-agent",
    IntentType.GREETING: "greeting-agent",
}


# ported from src/agents/agent-router.service.ts
class AgentRouterService:
    _logger = logging.getLogger("AgentRouterService")

    def __init__(self, agent_registry: AgentRegistryService) -> None:
        self.agent_registry = agent_registry

    def select_agent(self, intent: str | None) -> IAgent | None:
        """selectAgent(intent). GENERAL_HEALTH_QUERY, CLARIFICATION, UNKNOWN and anything else -> general health."""
        agent_id = (
            _INTENT_AGENT.get(intent, "general-health-agent") if isinstance(intent, str) else ("general-health-agent")
        )
        agent = self.agent_registry.get_agent(agent_id)
        if not agent:
            self._logger.warning("Agent '%s' not found in registry. Falling back to 'general-health-agent'.", agent_id)
            return self.agent_registry.get_agent("general-health-agent") or self.agent_registry.get_agent(
                "greeting-agent"
            )
        return agent


agent_registry = AgentRegistryService.with_all_agents()
agent_router = AgentRouterService(agent_registry)
