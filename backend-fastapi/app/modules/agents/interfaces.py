"""Agent contract. Ported from src/agents/interfaces/agent.interface.ts.

Requests and results are plain dicts with the TS (camelCase) keys, so they serialise exactly as the old objects:

    AgentProcessRequest = {sessionId, inputText, intentMetadata, clinicalContext?, correlationId}
    AgentProcessResult  = {agentId, responseType, content, suggestedFollowUp?}

A key that is absent reads as undefined (app.core.jsjson.UNDEFINED); a key holding UNDEFINED is dropped from JSON.
"""

from __future__ import annotations

from typing import Any, Protocol

AgentProcessRequest = dict[str, Any]
AgentProcessResult = dict[str, Any]


class IAgent(Protocol):
    @property
    def agent_id(self) -> str: ...

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult: ...
