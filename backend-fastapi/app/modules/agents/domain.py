"""Deterministic domain agents. Ported from src/agents/domain/*.agent.ts.

Patient-facing text comes from agent_messages.json, exported from the old compiled agents (byte-identical).
Property reads follow JavaScript (a missing key is undefined, reading from null/undefined throws TypeError).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.jstext import js_strict_equal
from app.modules.agents._js import js_array, js_join, js_or, js_template, js_truthy, opt_prop, prop
from app.modules.agents.interfaces import AgentProcessRequest, AgentProcessResult

M: dict[str, Any] = json.loads((Path(__file__).parent / "agent_messages.json").read_text(encoding="utf-8"))


def _empty(value: Any) -> bool:
    """`!value || value.length === 0`"""
    return not js_truthy(value) or js_strict_equal(prop(value, "length"), 0)


# ported from src/agents/domain/allergy.agent.ts
class AllergyAgent:
    agent_id = "allergy-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        ctx = prop(request, "clinicalContext")
        if not js_truthy(ctx) or _empty(prop(ctx, "allergies")):
            return {"agentId": self.agent_id, "responseType": "text", "content": dict(M["allergy_empty"])}
        allergy_list = [
            {"allergen": prop(a, "allergen"), "severity": prop(a, "severity")}
            for a in js_array(prop(ctx, "allergies"), "ctx.allergies")
        ]
        names = js_join([a["allergen"] for a in allergy_list], ", ")
        return {
            "agentId": self.agent_id,
            "responseType": "text",
            "content": {
                "hi": M["allergy_list_hi"][0] + names,
                "en": M["allergy_list_en"][0] + names,
                "allergies": allergy_list,
            },
        }


# ported from src/agents/domain/diagnosis.agent.ts
class DiagnosisAgent:
    agent_id = "diagnosis-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        ctx = prop(request, "clinicalContext")
        if not js_truthy(ctx) or _empty(prop(ctx, "diagnoses")):
            return {"agentId": self.agent_id, "responseType": "text", "content": dict(M["diagnosis_empty"])}
        diag_list = [
            {"condition": prop(d, "conditionName"), "status": prop(d, "status")}
            for d in js_array(prop(ctx, "diagnoses"), "ctx.diagnoses")
        ]
        names = js_join([d["condition"] for d in diag_list], ", ")
        return {
            "agentId": self.agent_id,
            "responseType": "text",
            "content": {
                "hi": M["diagnosis_list_hi"][0] + names,
                "en": M["diagnosis_list_en"][0] + names,
                "diagnoses": diag_list,
            },
        }


# ported from src/agents/domain/lab-report.agent.ts
class LabReportAgent:
    agent_id = "lab-report-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        ctx = prop(request, "clinicalContext")
        if not js_truthy(ctx) or _empty(prop(ctx, "labResults")):
            return {"agentId": self.agent_id, "responseType": "trend_vital", "content": dict(M["lab_empty"])}
        lab_list = [
            {
                "test": prop(lab, "testName"),
                "value": prop(lab, "value"),
                "unit": prop(lab, "unit"),
                "interpretation": prop(lab, "interpretation"),
            }
            for lab in js_array(prop(ctx, "labResults"), "ctx.labResults")
        ]
        items = ", ".join(
            f"{js_template(x['test'])}: {js_template(js_or(x['value'], ''))} {js_template(js_or(x['unit'], ''))}"
            for x in lab_list
        )
        return {
            "agentId": self.agent_id,
            "responseType": "trend_vital",
            "content": {
                "hi": M["lab_list_hi"][0] + items,
                "en": M["lab_list_en"][0] + items,
                "labResults": lab_list,
            },
        }


# ported from src/agents/domain/medication.agent.ts
class MedicationAgent:
    """Relies strictly on the uploaded prescription; never falls back to EHR medications."""

    agent_id = "medication-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        ctx = prop(request, "clinicalContext")
        is_hindi = js_strict_equal(prop(prop(request, "intentMetadata"), "language"), "hi")
        prescriptions = js_or(opt_prop(ctx, "prescriptions"), [])
        if js_strict_equal(prop(prescriptions, "length"), 0):
            return {"agentId": self.agent_id, "responseType": "medication", "content": dict(M["medication_empty"])}
        med_list = [
            {
                "name": prop(p, "medicationName"),
                "dosage": js_or(prop(p, "instructions"), ""),
                "frequency": js_or(prop(p, "instructions"), "As prescribed"),
                "status": prop(p, "status"),
            }
            for p in js_array(prescriptions, "prescriptions")
        ]
        names = js_join([m["name"] for m in med_list], ", ")
        en = M["medication_list_en"][0] + names + M["medication_list_en"][1]
        return {
            "agentId": self.agent_id,
            "responseType": "medication",
            "content": {
                "hi": M["medication_list_hi"][0] + names + M["medication_list_hi"][1] if is_hindi else en,
                "en": en,
                "medications": med_list,
            },
        }


# ported from src/agents/domain/general-health.agent.ts
class GeneralHealthAgent:
    agent_id = "general-health-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        return {"agentId": self.agent_id, "responseType": "text", "content": dict(M["general"])}


# ported from src/agents/domain/greeting.agent.ts
class GreetingAgent:
    agent_id = "greeting-agent"

    async def process(self, request: AgentProcessRequest) -> AgentProcessResult:
        return {"agentId": self.agent_id, "responseType": "text", "content": dict(M["greeting"])}


__all__ = [
    "AllergyAgent",
    "DiagnosisAgent",
    "GeneralHealthAgent",
    "GreetingAgent",
    "LabReportAgent",
    "MedicationAgent",
]
