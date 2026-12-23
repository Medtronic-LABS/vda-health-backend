"""Group 7: old Jest specs for the LangSmith tracer and the telemetry controller, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/observability/langsmith-tracer.service.spec.ts (LangSmithTracer; step options/results use the TS camelCase keys)
- src/observability/telemetry.controller.spec.ts (the NestJS test module becomes a FastAPI app with the router and a
  monkeypatched `tracer()`)
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.observability import telemetry_router
from app.modules.observability.tracer import LangSmithTracer, calculate_cost

# ── langsmith-tracer.service.spec.ts ──


@pytest.fixture
def svc() -> LangSmithTracer:
    """LANGCHAIN/LANGSMITH keys blank in the unit settings: local telemetry mode."""
    return LangSmithTracer()


async def _start(svc: LangSmithTracer, session: str, corr: str, text: str, **kw: Any) -> Any:
    return await svc.start_turn(session_id=session, correlation_id=corr, input_text=text, **kw)


def test_should_initialize_successfully_in_local_telemetry_mode_when_api_key_is_not_present(
    svc: LangSmithTracer,
) -> None:
    assert svc is not None
    assert svc.client is None


async def test_should_start_a_turn_trace_and_return_valid_context_without_throwing(svc: LangSmithTracer) -> None:
    context = await _start(
        svc, "session-test-01", "corr-test-01", "नमस्ते डॉक्टर साहब", language="hi", tenant_id="tenant-demo"
    )
    assert re.match(r"^turn-\d+-", context.id)
    assert context.session_id == "session-test-01"
    assert context.steps == []
    assert context.start_time > 0


def test_should_calculate_accurate_costs_for_gemini_flash_tokens() -> None:
    cost = calculate_cost(
        "gemini", "gemini-3.5-flash", {"promptTokens": 10000, "completionTokens": 2000, "totalTokens": 12000}
    )
    assert cost == pytest.approx(0.00135, abs=0.5e-5)


def test_accounts_for_gemini_thinking_tokens_separately_from_visible_completion() -> None:
    cost = calculate_cost(
        "gemini",
        "gemini-3.5-flash",
        {
            "promptTokens": 664,
            "completionTokens": 187,
            "totalTokens": 1601,
            "providerReportedTotalTokens": 1601,
            "thoughtsTokens": 750,
        },
    )
    assert cost == pytest.approx(0.0003309, abs=0.5e-7)


def test_should_calculate_accurate_costs_for_gemini_pro_tokens() -> None:
    cost = calculate_cost(
        "gemini", "gemini-1.5-pro", {"promptTokens": 10000, "completionTokens": 2000, "totalTokens": 12000}
    )
    assert cost == pytest.approx(0.0225, abs=0.5e-4)


def test_should_calculate_the_configured_sarvam_estimate_for_an_api_invocation() -> None:
    assert calculate_cost("sarvam", "sarvam-translate-v1", None) == 0.001


def test_should_charge_0_for_local_xenova_embedding_inference() -> None:
    assert calculate_cost("xenova", "all-MiniLM-L6-v2", {"totalTokens": 500}) == 0


async def test_should_trace_a_necessary_step_and_record_latency_and_cost(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-test-02", "corr-test-02", "मेरी बीपी की दवा क्या है?")

    async def fn() -> dict[str, Any]:
        await asyncio.sleep(0.01)
        return {
            "intent": "MEDICATION_INQUIRY",
            "confidence": 0.95,
            "usage": {"promptTokens": 1500, "completionTokens": 80, "totalTokens": 1580},
        }

    result = await svc.trace_step(
        context,
        {
            "name": "intent_classification",
            "runType": "llm",
            "provider": "gemini",
            "model": "gemini-3.5-flash",
            "necessity": "NECESSARY",
            "necessityReason": "Identifies patient medication intent",
        },
        fn,
    )
    assert result["intent"] == "MEDICATION_INQUIRY"
    assert len(context.steps) == 1
    step = context.steps[0]
    assert step["stepName"] == "intent_classification"
    assert step["provider"] == "gemini"
    assert step["necessity"] == "NECESSARY"
    assert step["latencyMs"] >= 10
    assert step["costUsd"] > 0
    assert step["isRetry"] is False


async def test_should_record_redundant_or_bypassed_steps_correctly(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-test-03", "corr-test-03", "Hello doctor", language="en")
    svc.record_step_directly(
        context,
        {
            "name": "language_detection",
            "runType": "tool",
            "provider": "sarvam",
            "necessity": "REDUNDANT",
            "necessityReason": 'Client header already provided language "en"',
        },
        {"latencyMs": 0, "executed": False},
    )
    assert len(context.steps) == 1
    assert context.steps[0]["necessity"] == "REDUNDANT"
    assert context.steps[0]["latencyMs"] == 0
    assert context.steps[0]["executed"] is False
    assert context.steps[0]["costUsd"] == 0


async def test_marks_a_gemini_step_without_provider_usage_as_unavailable_rather_than_free(
    svc: LangSmithTracer,
) -> None:
    context = await _start(svc, "session-usage-unavailable", "corr-usage-unavailable", "Classify this message")

    async def fn() -> dict[str, Any]:
        return {"category": "UNKNOWN"}

    await svc.trace_step(
        context,
        {
            "name": "intent_classification",
            "runType": "llm",
            "provider": "gemini",
            "model": "gemini-3.5-flash",
            "necessity": "NECESSARY",
        },
        fn,
    )
    assert context.steps[0]["usageStatus"] == "UNAVAILABLE"
    assert context.steps[0]["costStatus"] == "UNAVAILABLE"
    assert context.steps[0]["costUsd"] == 0


async def test_should_track_preventable_retries_with_appropriate_necessity_tag(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-test-04", "corr-test-04", "Where is the nearest hospital?")

    async def fn() -> dict[str, Any]:
        return {"json": {"summary": "Near hospital"}, "usage": {"promptTokens": 800, "completionTokens": 50}}

    await svc.trace_step(
        context,
        {
            "name": "patient_response_retry",
            "runType": "llm",
            "provider": "gemini",
            "model": "gemini-3.5-flash",
            "isRetry": True,
            "necessity": "PREVENTABLE_RETRY",
            "necessityReason": "JSON format invalid in initial response",
        },
        fn,
    )
    assert len(context.steps) == 1
    assert context.steps[0]["isRetry"] is True
    assert context.steps[0]["necessity"] == "PREVENTABLE_RETRY"


async def test_preserves_provider_totals_separately_from_visible_input_and_output(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-provider-total", "corr-provider-total", "Classify my request")

    async def fn() -> dict[str, Any]:
        return {
            "usage": {
                "promptTokens": 664,
                "completionTokens": 187,
                "totalTokens": 1601,
                "providerReportedTotalTokens": 1601,
                "thoughtsTokens": 750,
            }
        }

    await svc.trace_step(
        context,
        {"name": "intent_classification", "runType": "llm", "provider": "gemini", "model": "gemini-3.5-flash"},
        fn,
    )
    summary = await svc.end_turn(
        context, {"responseType": "text", "intent": "UNKNOWN", "selectedAgent": "test-agent", "safetyStatus": "SAFE"}
    )
    assert summary["totalPromptTokens"] == 664
    assert summary["totalCompletionTokens"] == 187
    assert summary["totalProviderReportedTokens"] == 1601
    assert summary["totalThinkingTokens"] == 750


async def test_should_compute_turn_efficiency_and_generate_optimization_tips(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-opt-01", "corr-opt-01", "Need help with blood pressure")
    # 1. Redundant language detect
    svc.record_step_directly(
        context,
        {"name": "language_detection", "runType": "tool", "provider": "sarvam", "necessity": "REDUNDANT"},
        {"latencyMs": 120, "executed": False},
    )

    # 2. Necessary safety gate
    async def safety() -> dict[str, Any]:
        return {"status": "SAFE"}

    await svc.trace_step(
        context,
        {"name": "safety_gate_pre_evaluation", "runType": "tool", "provider": "safety-gate", "necessity": "NECESSARY"},
        safety,
    )

    # 3. Necessary intent classification
    async def intent() -> dict[str, Any]:
        return {"intent": "MEDICATION_INQUIRY", "usage": {"promptTokens": 500, "completionTokens": 50}}

    await svc.trace_step(
        context,
        {
            "name": "intent_classification",
            "runType": "llm",
            "provider": "gemini",
            "model": "gemini-3.5-flash",
            "necessity": "NECESSARY",
        },
        intent,
    )

    # 4. Preventable retry
    async def retry() -> dict[str, Any]:
        return {"usage": {"promptTokens": 600, "completionTokens": 70}}

    await svc.trace_step(
        context,
        {
            "name": "patient_response_retry",
            "runType": "llm",
            "provider": "gemini",
            "model": "gemini-3.5-flash",
            "isRetry": True,
            "necessity": "PREVENTABLE_RETRY",
        },
        retry,
    )
    summary = await svc.end_turn(
        context,
        {
            "responseType": "text",
            "content": {"summary": "Advice given"},
            "intent": "MEDICATION_INQUIRY",
            "selectedAgent": "medication-agent",
            "safetyStatus": "SAFE",
        },
    )
    assert summary["totalCalls"] == 3
    assert summary["necessaryCalls"] == 2
    assert summary["unnecessaryCalls"] == 0
    assert summary["preventableRetries"] == 1
    assert summary["efficiencyScorePercent"] == 67
    assert summary["totalCostUsd"] > 0
    # Check optimization advice
    assert any("redundant Sarvam" in r for r in summary["optimizationRecommendations"])
    assert any("schema constraints" in r for r in summary["optimizationRecommendations"])


async def test_should_return_aggregated_cost_summary_across_recent_turns(svc: LangSmithTracer) -> None:
    context = await _start(svc, "session-cost-01", "corr-cost-01", "Test cost summary")
    await svc.end_turn(
        context, {"responseType": "text", "intent": "TEST", "selectedAgent": "test-agent", "safetyStatus": "SAFE"}
    )
    summary = svc.get_cost_summary()
    assert summary["totalTurns"] == 1
    assert summary["totalCostUsd"] >= 0
    assert summary["avgLatencyMs"] >= 0
    assert isinstance(summary["optimizationTips"], list)


# ── telemetry.controller.spec.ts ──

TRACE = {
    "turnId": "turn-123",
    "sessionId": "sess-1",
    "correlationId": "corr-1",
    "timestamp": "2026-01-01T00:00:00.000Z",
    "inputExcerpt": "Hello",
    "intent": "GREETING",
    "totalLatencyMs": 150,
    "totalCostUsd": 0.0001,
    "totalCalls": 2,
    "necessaryCalls": 2,
    "unnecessaryCalls": 0,
    "preventableRetries": 0,
    "efficiencyScorePercent": 100,
    "steps": [],
    "optimizationRecommendations": [],
}
COST = {
    "totalTurns": 1,
    "totalCostUsd": 0.0001,
    "totalTokens": 500,
    "avgLatencyMs": 150,
    "unnecessaryCallsRate": 0,
    "optimizationTips": [],
}


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, mock.Mock]:
    fake = mock.Mock()
    fake.get_recent_traces.return_value = [TRACE]
    fake.get_cost_summary.return_value = COST
    monkeypatch.setattr(telemetry_router, "tracer", lambda: fake)
    app = FastAPI()
    app.include_router(telemetry_router.router)
    return TestClient(app), fake


def test_telemetry_controller_should_be_defined(telemetry: tuple[TestClient, mock.Mock]) -> None:
    # NestJS DI wiring has no Python equivalent: check the router exposes both controller routes.
    paths = {getattr(r, "path", None) for r in telemetry_router.router.routes}
    assert {"/telemetry/traces", "/telemetry/cost-summary"} <= paths


def test_should_return_recent_traces_from_service(telemetry: tuple[TestClient, mock.Mock]) -> None:
    client, fake = telemetry
    traces = client.get("/telemetry/traces", params={"limit": "10"}).json()
    assert len(traces) == 1
    assert traces[0]["turnId"] == "turn-123"
    fake.get_recent_traces.assert_called_with(10)


def test_should_return_cost_summary_from_service(telemetry: tuple[TestClient, mock.Mock]) -> None:
    client, fake = telemetry
    summary = client.get("/telemetry/cost-summary").json()
    assert summary["totalTurns"] == 1
    assert summary["totalCostUsd"] == 0.0001
    fake.get_cost_summary.assert_called()
