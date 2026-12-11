"""Agents (src/agents/ and src/ai/agents/). The orchestrator uses `agent_router.select_agent(intent)`,
`await agent.process(request)`, `agent.agent_id` and `AgentKnowledgeMapper.get_target_domain(...)`."""

from app.modules.agents.knowledge_mapper import AgentKnowledgeMapper
from app.modules.agents.registry import AgentRegistryService, AgentRouterService, agent_registry, agent_router

__all__ = ["AgentKnowledgeMapper", "AgentRegistryService", "AgentRouterService", "agent_registry", "agent_router"]
