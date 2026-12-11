"""Group 6: agents (src/agents/, src/ai/agents/) against the OLD compiled classes.

The fixture (made in Node from Backend/dist) holds 4,840 cases: routing + processing over every IntentType x
AuthorityCategory x hi/en (with the chat questions and every golden turn's input_text as inputText), every agent x
13 language/intentMetadata shapes x 27 clinical contexts (including the shapes that make the old code throw),
AgentKnowledgeMapper over every agent name/intent/domain, and the registry/router with partial agent sets.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.jsjson import UNDEFINED, js_stringify
from app.modules.agents import AgentKnowledgeMapper, AgentRegistryService, AgentRouterService, agent_router
from app.modules.agents.domain import (
    AllergyAgent,
    DiagnosisAgent,
    GeneralHealthAgent,
    GreetingAgent,
    LabReportAgent,
    MedicationAgent,
)
from app.modules.agents.navigation import (
    AdherenceAgent,
    FacilityAgent,
    ReferralAgent,
    SchemeAgent,
    TeleconsultationAgent,
)

_DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "agents_old_backend.json").read_text(encoding="utf-8")
)
OMIT: str = _DATA["omit"]
CASES: list[dict[str, Any]] = _DATA["cases"]

AGENTS: dict[str, type] = {
    "medication": MedicationAgent,
    "lab_report": LabReportAgent,
    "diagnosis": DiagnosisAgent,
    "allergy": AllergyAgent,
    "general_health": GeneralHealthAgent,
    "greeting": GreetingAgent,
    "scheme": SchemeAgent,
    "facility": FacilityAgent,
    "referral": ReferralAgent,
    "adherence": AdherenceAgent,
    "teleconsultation": TeleconsultationAgent,
}


def _arg(value: Any) -> Any:
    return UNDEFINED if value == OMIT else value


async def _run(fn: Any) -> dict[str, Any]:
    try:
        return {"ok": json.loads(js_stringify(await fn()))}
    except TypeError:
        return {"error": "TypeError"}


def _sync(fn: Any) -> Any:
    async def wrapper() -> Any:
        return fn()

    return wrapper


def _ids(case: dict[str, Any]) -> str:
    return case["kind"]


def _registry(case: dict[str, Any]) -> AgentRegistryService:
    reg = AgentRegistryService(**{f"{k}_agent": cls() for k, cls in AGENTS.items() if k in case["subset"]})
    if case["init"]:
        reg.on_module_init()
    return reg


@pytest.mark.parametrize("case", CASES, ids=_ids)
async def test_agents_match_old_backend(case: dict[str, Any]) -> None:
    kind = case["kind"]
    if kind == "route":
        agent = agent_router.select_agent(case["intent"])
        assert agent is not None
        got: Any = {"agentId": agent.agent_id, "result": await _run(lambda: agent.process(case["request"]))}
    elif kind == "process":
        agent = AGENTS[case["agent"]]()
        got = await _run(lambda: agent.process(case["request"]))
    elif kind == "domain":
        name, intent = _arg(case["name"]), _arg(case["intent"])
        got = await _run(
            _sync(
                lambda: AgentKnowledgeMapper.get_target_domain(
                    None if name is UNDEFINED else name, None if intent is UNDEFINED else intent
                )
            )
        )
    elif kind == "permitted":
        name = _arg(case["name"])
        got = await _run(
            _sync(lambda: AgentKnowledgeMapper.is_domain_permitted(None if name is UNDEFINED else name, case["domain"]))
        )
    elif kind == "registry":
        a = _registry(case).get_agent(case["id"])
        got = a.agent_id if a else None
    else:
        assert kind == "select"
        a = AgentRouterService(_registry(case)).select_agent(case["intent"])
        got = a.agent_id if a else None
    assert got == case["expected"]


# ---- ported Jest cases --------------------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="old test expects general-health-agent -> preventive_health; the old mapper returns clinical_guidelines "
    "(the test fails on the reference commit too)",
)
def test_should_verify_agentknowledgemapper_binds_agents_to_correct_domains() -> None:
    # test/knowledge-rag.e2e-spec.ts:527 (16.)
    assert AgentKnowledgeMapper.get_target_domain("medication-agent") == "medication"
    assert AgentKnowledgeMapper.get_target_domain("lab-report-agent") == "laboratory"
    assert AgentKnowledgeMapper.get_target_domain("diagnosis-agent") == "disease"
    assert AgentKnowledgeMapper.get_target_domain("general-health-agent") == "preventive_health"
    assert AgentKnowledgeMapper.get_target_domain("scheme-agent") == "government_schemes"
    assert AgentKnowledgeMapper.get_target_domain("facility-agent") == "healthcare_facilities"
    assert AgentKnowledgeMapper.get_target_domain("referral-agent") == "referral_protocols"
