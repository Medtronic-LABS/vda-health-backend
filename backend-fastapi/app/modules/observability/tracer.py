"""LangSmithTracerService: per-turn step telemetry (latency, token usage, cost, call necessity).

Ported from src/observability/langsmith-tracer.service.ts. Every turn summary is kept in an in-memory ring buffer
(last 100, newest first) that GET /telemetry/traces and /telemetry/cost-summary serve, whether or not LangSmith is
configured. When a LangSmith key is set, runs are also posted to LangSmith (docs/migration-guide.md §8: the key
alone switches tracing on).
"""

from __future__ import annotations

import logging
import math
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, TypeVar

from app.core.config import get_settings
from app.core.jsjson import js_iso
from app.core.jsregex import js_test

logger = logging.getLogger("LangSmithTracerService")
T = TypeVar("T")
MAX_RECENT_SUMMARIES = 100


def _now_ms() -> int:
    return int(time.time() * 1000)


def _to_fixed(value: float, digits: int) -> float:
    """Number(value.toFixed(digits)): exact binary value, ties away from zero (larger n)."""
    return float(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def _js_round(value: float) -> int:
    """Math.round"""
    return math.floor(value + 0.5)


def _base36_fraction(x: float) -> str:
    """Math.random().toString(36) digits after "0." (V8 prints the shortest round-trip digits)."""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = []
    for _ in range(11):
        x *= 36
        d = int(x)
        out.append(digits[d])
        x -= d
        if x == 0:
            break
    return "".join(out)


def _prop(obj: Any, key: str) -> Any:
    """obj[key] for a JSON-shaped dict or a result object (dataclass)."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _finite(value: Any) -> bool:
    """Number.isFinite (no coercion)"""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _number(*values: Any) -> float | int:
    """Number(a || b || 0)"""
    for v in values:
        if v:
            if isinstance(v, bool):
                return 1
            if isinstance(v, int | float):
                return v
            try:
                return float(v) if "." in str(v) else int(str(v))
            except ValueError:
                return math.nan
    return 0


@dataclass
class TurnTraceContext:
    id: str
    session_id: str
    correlation_id: str
    input_text: str
    language: str | None
    tenant_id: str | None
    external_id: str | None
    start_time: int
    root_run: Any = None
    steps: list[dict[str, Any]] = field(default_factory=list)


class LangSmithTracer:
    def __init__(self) -> None:
        settings = get_settings()
        self.is_tracing_configured = settings.langsmith_enabled
        self.project_name = settings.langsmith_project
        self.recent_summaries: list[dict[str, Any]] = []
        self.client: Any = None
        if self.is_tracing_configured and settings.langsmith_api_key:
            try:
                from langsmith import Client

                self.client = Client(api_key=settings.langsmith_api_key, api_url=settings.langsmith_endpoint)
                logger.info(
                    '[LangSmithTracer] Initialized LangSmith client for project "%s" at %s',
                    self.project_name,
                    settings.langsmith_endpoint,
                )
            except Exception as err:
                logger.warning(
                    "[LangSmithTracer] Could not initialize LangSmith client: %s. Running in local telemetry mode.", err
                )
        else:
            logger.info(
                "[LangSmithTracer] Running in local telemetry mode (LANGCHAIN_API_KEY not set). Cost, latency, and "
                "call necessity are tracked in-memory."
            )

    # ---- turns ------------------------------------------------------------------------------------------------

    async def start_turn(
        self,
        *,
        session_id: str,
        correlation_id: str,
        input_text: str,
        language: str | None = None,
        tenant_id: str | None = None,
        external_id: str | None = None,
    ) -> TurnTraceContext:
        turn_id = f"turn-{_now_ms()}-{_base36_fraction(random.random())[:5]}"
        start = _now_ms()
        root_run = None
        if self.client is not None:
            try:
                from langsmith.run_trees import RunTree

                root_run = RunTree(
                    name="vda_conversation_turn",
                    run_type="chain",
                    inputs={
                        "turnId": turn_id,
                        "sessionId": session_id,
                        "correlationId": correlation_id,
                        "inputText": input_text,
                        "language": language or "unspecified",
                    },
                    ls_client=self.client,
                    project_name=self.project_name,
                    tags=["vda-turn", f"lang:{language or 'detect'}", f"tenant:{tenant_id or 'unknown'}"],
                    extra={
                        "metadata": {
                            "sessionId": session_id,
                            "correlationId": correlation_id,
                            "tenantId": tenant_id,
                            "actingPrincipal": external_id,
                        }
                    },
                )
                root_run.post()
            except Exception as err:
                logger.warning("[LangSmithTracer] Failed to post root run: %s", err)
                root_run = None
        return TurnTraceContext(
            turn_id, session_id, correlation_id, input_text, language, tenant_id, external_id, start, root_run
        )

    async def trace_step(self, context: TurnTraceContext, options: dict[str, Any], fn: Callable[[], Awaitable[T]]) -> T:
        """traceStep(context, options, fn). `options` uses the TS StepTraceOptions keys (name, runType, provider,
        model, inputs, necessity, necessityReason, tags, metadata, isRetry)."""
        step_start = _now_ms()
        child = None
        if context.root_run is not None:
            try:
                child = context.root_run.create_child(
                    name=options["name"],
                    run_type=options["runType"],
                    inputs=options.get("inputs") or {},
                    tags=[
                        options["name"],
                        options.get("provider") or "unknown",
                        f"necessity:{options.get('necessity') or 'NECESSARY'}",
                        *(options.get("tags") or []),
                    ],
                    extra={
                        "metadata": {
                            "provider": options.get("provider"),
                            "model": options.get("model"),
                            "necessity": options.get("necessity") or "NECESSARY",
                            "necessityReason": options.get("necessityReason"),
                            "isRetry": options.get("isRetry") or False,
                            "correlationId": context.correlation_id,
                            **(options.get("metadata") or {}),
                        }
                    },
                )
                child.post()
            except Exception as err:
                logger.warning('[LangSmithTracer] Failed to post child run "%s": %s', options["name"], err)
                child = None
        error: BaseException | None = None
        result: Any = None
        try:
            result = await fn()
            return result  # type: ignore[no-any-return]
        except BaseException as err:
            error = err
            raise
        finally:
            duration = _now_ms() - step_start
            provider = _result_string(result, "provider") or options.get("provider") or "rule-engine"
            model = _result_string(result, "model") or options.get("model") or "default"
            usage = _extract_usage(result)
            cost, usage_status, cost_status = _accounting(provider, model, usage, True)
            necessity = options.get("necessity") or "NECESSARY"
            reason = options.get("necessityReason") or (
                "Required for primary flow" if necessity == "NECESSARY" else "Optional or redundant invocation"
            )
            context.steps.append(
                _step(
                    options, provider, model, duration, cost, usage, usage_status, cost_status, True, necessity,
                    reason, _message(error) if error is not None else None,
                )
            )  # fmt: skip
            if child is not None:
                try:
                    child.end(outputs=_sanitize_output(result), error=_message(error) if error is not None else None)
                    child.patch()
                except Exception as err:
                    logger.warning('[LangSmithTracer] Failed to patch child run "%s": %s', options["name"], err)

    def record_step_directly(self, context: TurnTraceContext, options: dict[str, Any], result: dict[str, Any]) -> None:
        """recordStepDirectly: a completed, skipped or bypassed step (e.g. handled deterministically)."""
        executed = result.get("executed", True)
        provider = options.get("provider") or "rule-engine"
        model = options.get("model") or "default"
        usage = result.get("usage")
        cost, usage_status, cost_status = _accounting(provider, model, usage, executed)
        context.steps.append(
            _step(
                options, provider, model, result["latencyMs"], cost, usage, usage_status, cost_status, executed,
                options.get("necessity") or "NECESSARY",
                options.get("necessityReason") or "Directly recorded execution", result.get("error"),
            )
        )  # fmt: skip

    async def end_turn(self, context: TurnTraceContext, turn_result: dict[str, Any]) -> dict[str, Any]:
        total_latency = _now_ms() - context.start_time
        total_cost = 0.0
        prompt = completion = provider_total = thinking = cached = tool_use = 0
        necessary = unnecessary = retries = 0
        for step in context.steps:
            total_cost += step["costUsd"]
            usage = step.get("usage")
            if usage:
                prompt += usage.get("promptTokens") or 0
                completion += usage.get("completionTokens") or 0
                provider_total += usage.get("providerReportedTotalTokens") or usage.get("totalTokens") or 0
                thinking += usage.get("thoughtsTokens") or 0
                cached += usage.get("cachedContentTokens") or 0
                tool_use += usage.get("toolUsePromptTokens") or 0
            if step["executed"] and step["necessity"] == "NECESSARY":
                necessary += 1
            elif step["executed"] and step["necessity"] in ("UNNECESSARY", "REDUNDANT"):
                unnecessary += 1
            if step["executed"] and (step["isRetry"] or step["necessity"] == "PREVENTABLE_RETRY"):
                retries += 1
        total_calls = sum(1 for s in context.steps if s["executed"])
        efficiency = _js_round(necessary / total_calls * 100) if total_calls > 0 else 100
        advice = _optimization_advice(context, turn_result)
        summary: dict[str, Any] = {
            "turnId": context.id,
            "sessionId": context.session_id,
            "correlationId": context.correlation_id,
            "timestamp": js_iso(datetime.now(UTC)),
            "inputExcerpt": _utf16_slice(context.input_text, 100),
            "intent": turn_result.get("intent"),
            "selectedAgent": turn_result.get("selectedAgent"),
            "safetyStatus": turn_result.get("safetyStatus"),
            "totalLatencyMs": total_latency,
            "totalCostUsd": _to_fixed(total_cost, 6),
            "totalPromptTokens": prompt,
            "totalCompletionTokens": completion,
            "totalProviderReportedTokens": provider_total,
            "totalThinkingTokens": thinking,
            "totalCachedContentTokens": cached,
            "totalToolUsePromptTokens": tool_use,
            "totalCalls": total_calls,
            "necessaryCalls": necessary,
            "unnecessaryCalls": unnecessary,
            "preventableRetries": retries,
            "efficiencyScorePercent": efficiency,
            "steps": context.steps,
            "optimizationRecommendations": advice,
        }
        run_id = getattr(context.root_run, "id", None)
        if run_id:
            summary["langsmithUrl"] = f"https://smith.langchain.com/o/{self.project_name}/runs/{run_id}"
        self.recent_summaries.insert(0, summary)
        if len(self.recent_summaries) > MAX_RECENT_SUMMARIES:
            self.recent_summaries.pop()
        if context.root_run is not None:
            try:
                context.root_run.end(
                    outputs={
                        "responseType": turn_result.get("responseType"),
                        "intent": turn_result.get("intent"),
                        "selectedAgent": turn_result.get("selectedAgent"),
                        "safetyStatus": turn_result.get("safetyStatus"),
                        "summary": (turn_result.get("content") or {}).get("summary"),
                    }
                )
                context.root_run.patch()
            except Exception as err:
                logger.warning("[LangSmithTracer] Failed to close root run: %s", err)
        logger.info(
            "[LangSmithTelemetry] turn=%s session=%s intent=%s latency=%sms cost=$%.6f visible_tokens=%s "
            "provider_total_tokens=%s thinking_tokens=%s calls=%s (necessary=%s, unnecessary=%s, retries=%s) "
            "efficiency=%s%%",
            context.id, context.session_id, turn_result.get("intent"), total_latency, summary["totalCostUsd"],
            prompt + completion, provider_total, thinking, total_calls, necessary, unnecessary, retries, efficiency,
        )  # fmt: skip
        return summary

    # ---- reads -------------------------------------------------------------------------------------------------

    def get_recent_traces(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.recent_summaries[: min(limit, MAX_RECENT_SUMMARIES)]

    def get_cost_summary(self) -> dict[str, Any]:
        if not self.recent_summaries:
            return {
                "totalTurns": 0,
                "totalCostUsd": 0,
                "totalTokens": 0,
                "avgLatencyMs": 0,
                "unnecessaryCallsRate": 0,
                "optimizationTips": ["No conversation turns recorded yet."],
            }
        cost = 0.0
        tokens = latency = calls = unnecessary = 0
        tips: dict[str, None] = {}
        for s in self.recent_summaries:
            cost += s["totalCostUsd"]
            tokens += s["totalPromptTokens"] + s["totalCompletionTokens"]
            latency += s["totalLatencyMs"]
            calls += s["totalCalls"]
            unnecessary += s["unnecessaryCalls"] + s["preventableRetries"]
            for tip in s["optimizationRecommendations"]:
                tips.setdefault(tip)
        n = len(self.recent_summaries)
        return {
            "totalTurns": n,
            "totalCostUsd": _to_fixed(cost, 6),
            "totalTokens": tokens,
            "avgLatencyMs": _js_round(latency / n),
            "unnecessaryCallsRate": _to_fixed(unnecessary / calls * 100, 1) if calls > 0 else 0,
            "optimizationTips": list(tips)[:5],
        }


# ---- helpers ----------------------------------------------------------------------------------------------------


def _utf16_slice(value: str, end: int) -> str:
    return value.encode("utf-16-le", "surrogatepass")[: end * 2].decode("utf-16-le", "replace")


def _message(err: BaseException) -> str:
    msg = getattr(err, "message", None)
    return msg if isinstance(msg, str) else str(err)


def _step(
    options: dict[str, Any],
    provider: str,
    model: str,
    latency: int,
    cost: float,
    usage: dict[str, Any] | None,
    usage_status: str,
    cost_status: str,
    executed: bool,
    necessity: str,
    reason: str,
    error: str | None,
) -> dict[str, Any]:
    """StepTraceResult in its key order; `undefined` usage/error keys are left out (as JSON.stringify does)."""
    step: dict[str, Any] = {
        "stepName": options["name"],
        "runType": options["runType"],
        "provider": provider,
        "model": model,
        "latencyMs": latency,
        "costUsd": cost,
    }
    if usage is not None:
        step["usage"] = usage
    step.update(
        {
            "usageStatus": usage_status,
            "costStatus": cost_status,
            "executed": executed,
            "necessity": necessity,
            "necessityReason": reason,
            "isRetry": options.get("isRetry") or False,
        }
    )
    if error is not None:
        step["error"] = error
    return step


def _result_string(result: Any, key: str) -> str | None:
    if not result or isinstance(result, str | int | float | bool):
        return None
    value = _prop(result, key)
    return value if isinstance(value, str) and value else None


def _extract_usage(result: Any) -> dict[str, Any] | None:
    if not result or isinstance(result, str | int | float | bool | list):
        return None
    u = _prop(result, "usage")
    if not isinstance(u, dict):
        return None
    usage: dict[str, Any] = {
        "promptTokens": _number(u.get("promptTokens"), u.get("promptTokenCount")),
        "completionTokens": _number(u.get("completionTokens"), u.get("candidatesTokenCount")),
        "totalTokens": _number(u.get("totalTokens"), u.get("totalTokenCount")),
        "providerReportedTotalTokens": _number(
            u.get("providerReportedTotalTokens"), u.get("totalTokenCount"), u.get("totalTokens")
        ),
    }
    for short, long in (
        ("thoughtsTokens", "thoughtsTokenCount"),
        ("cachedContentTokens", "cachedContentTokenCount"),
        ("toolUsePromptTokens", "toolUsePromptTokenCount"),
    ):
        if _finite(u.get(short)) or _finite(u.get(long)):
            usage[short] = _number(u.get(short), u.get(long))
    return usage


def calculate_cost(provider: str, model: str, usage: dict[str, Any] | None) -> float:
    if not usage and provider != "sarvam":
        return 0
    u = usage or {}
    if provider == "gemini" and js_test("flash", "i", model):
        return (u.get("promptTokens") or 0) * 0.000000075 + (
            (u.get("completionTokens") or 0) + (u.get("thoughtsTokens") or 0)
        ) * 0.0000003
    if provider == "gemini" and js_test("pro", "i", model):
        return (u.get("promptTokens") or 0) * 0.00000125 + (
            (u.get("completionTokens") or 0) + (u.get("thoughtsTokens") or 0)
        ) * 0.000005
    if provider == "sarvam":
        return 0.001
    if provider == "xenova":
        return 0
    if u.get("totalTokens"):
        return float(u["totalTokens"] * 0.0000001)
    return 0


def _accounting(provider: str, model: str, usage: dict[str, Any] | None, executed: bool) -> tuple[float, str, str]:
    if not executed:
        return 0, "NOT_APPLICABLE", "NOT_APPLICABLE"
    if provider == "gemini":
        if not usage:
            return 0, "UNAVAILABLE", "UNAVAILABLE"
        return calculate_cost(provider, model, usage), "REPORTED", "ACTUAL"
    if provider == "sarvam":
        return calculate_cost(provider, model, usage), "NOT_APPLICABLE", "ESTIMATED"
    return calculate_cost(provider, model, usage), "REPORTED" if usage else "NOT_APPLICABLE", "NOT_APPLICABLE"


def _sanitize_output(result: Any) -> dict[str, Any]:
    if not result:
        return {"status": "empty"}
    if isinstance(result, str):
        return {"textExcerpt": _utf16_slice(result, 200)}
    if isinstance(result, dict):
        return {
            k: v
            for k, v in result.items()
            if k not in ("password", "token", "apiKey", "audioBuffer", "audio", "transcript")
        }
    return {"value": str(result)}


def _optimization_advice(context: TurnTraceContext, turn_result: dict[str, Any]) -> list[str]:
    advice = []
    steps = context.steps
    if any(s["stepName"] == "language_detection" and s["necessity"] == "REDUNDANT" for s in steps):
        advice.append(
            "Client already supplied language: redundant Sarvam language detection call detected. Bypass to save "
            "~150ms and $0.001 per turn."
        )
    has_retries = any(s["isRetry"] for s in steps)
    if has_retries:
        advice.append(
            "Response generation required a retry due to invalid JSON schema. Enforcing stricter model schema "
            "constraints can eliminate duplicate token costs."
        )
    if turn_result.get("safetyStatus") == "ESCALATED_BY_RULE":
        advice.append(
            "Turn was safely escalated by deterministic SafetyGate, avoiding downstream LLM and knowledge retrieval "
            "costs."
        )
    if sum(1 for s in steps if s["runType"] == "llm") > 1 and not has_retries:
        advice.append(
            "Multiple LLM calls were made in this turn (e.g. classification + generation). Consider fused "
            "classification-generation or few-shot routing caching to reduce latency."
        )
    return advice


_tracer: LangSmithTracer | None = None


def tracer() -> LangSmithTracer:
    """The process-wide tracer (a NestJS singleton provider)."""
    global _tracer
    if _tracer is None:
        _tracer = LangSmithTracer()
    return _tracer
