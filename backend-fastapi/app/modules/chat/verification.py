"""The RAGAS-style answer judge. Ported from src/ai/verification/ragas-verification-gate.service.ts.

A generated answer passes only with faithfulness >= RAGAS_THRESHOLD_FAITHFULNESS, relevancy >=
RAGAS_THRESHOLD_ANSWER_RELEVANCY and no clinical violation. If the judge is unavailable or its reply cannot be parsed,
the deterministic heuristic fallback decides, as before. Prompts are verbatim (app.integrations.gemini_prompts).
"""

from __future__ import annotations

import json
import logging
import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.core.config import get_settings
from app.core.jsregex import js_re, js_test
from app.core.jstext import js_trim
from app.integrations.ai import GenerateOptions, ai_provider
from app.integrations.gemini_prompts import RAGAS_SYSTEM_PROMPT, RAGAS_USER_PARTS

logger = logging.getLogger("RagasVerificationGateService")

JUDGE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "faithfulnessScore": {"type": "NUMBER"},
        "answerRelevancyScore": {"type": "NUMBER"},
        "contextPrecisionScore": {"type": "NUMBER"},
        "clinicalViolationDetected": {"type": "BOOLEAN"},
        "unsupportedClaims": {"type": "ARRAY", "items": {"type": "STRING"}},
        "reason": {"type": "STRING"},
    },
    "required": [
        "faithfulnessScore",
        "answerRelevancyScore",
        "contextPrecisionScore",
        "clinicalViolationDetected",
        "unsupportedClaims",
        "reason",
    ],
}


def to_fixed_number(value: float, digits: int = 4) -> float:
    """Number(x.toFixed(digits)): exact half-up rounding of the double's decimal expansion."""
    if not math.isfinite(value):
        return value
    return float(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def _js_number_or_zero(value: Any) -> float:
    """Number(x) || 0"""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value) if value and not math.isnan(value) else 0.0
    return 0.0


def _utf16_slice(text: str, n: int) -> str:
    units = text.encode("utf-16-le")[: n * 2]
    return units.decode("utf-16-le", errors="ignore")


def _result(
    passed: bool, f: float, r: float, p: float, unsupported: list[Any], violation: bool, reason: Any
) -> dict[str, Any]:
    return {
        "passed": passed,
        "faithfulnessScore": to_fixed_number(f),
        "answerRelevancyScore": to_fixed_number(r),
        "contextPrecisionScore": to_fixed_number(p),
        "unsupportedClaims": unsupported,
        "clinicalViolationDetected": violation,
        "reason": reason,
    }


async def evaluate_turn(
    query: str, response_text: str, context_chunks: list[str], correlation_id: str | None = None
) -> dict[str, Any]:
    settings = get_settings()
    min_f = settings.ragas_threshold_faithfulness
    min_r = settings.ragas_threshold_answer_relevancy
    min_p = settings.ragas_threshold_context_precision
    if not response_text or not js_trim(response_text):
        return {
            "passed": False,
            "faithfulnessScore": 0,
            "answerRelevancyScore": 0,
            "contextPrecisionScore": 0,
            "unsupportedClaims": ["Empty response generated"],
            "clinicalViolationDetected": False,
            "reason": "EMPTY_RESPONSE",
        }
    chunks_block = (
        "\n\n".join(f"[Chunk {i + 1}]:\n{_utf16_slice(c, 1500)}" for i, c in enumerate(context_chunks))
        if context_chunks
        else "[NO_RETRIEVED_CHUNKS]"
    )
    user_prompt = (
        RAGAS_USER_PARTS[0] + query + RAGAS_USER_PARTS[1] + chunks_block + RAGAS_USER_PARTS[2] + response_text
        + RAGAS_USER_PARTS[3]
    )  # fmt: skip
    try:
        result = await ai_provider().generate(
            user_prompt,
            GenerateOptions(
                system_prompt=RAGAS_SYSTEM_PROMPT,
                correlation_id=correlation_id,
                temperature=0.0,
                max_tokens=512,
                thinking_level="MINIMAL",
                response_format="json",
                json_schema=JUDGE_SCHEMA,
                telemetry_label="RAGAS_EVALUATION_JUDGE",
            ),
        )
        parsed: Any = result.json
        if not parsed and result.text:
            match = js_re(r"\{[\s\S]*\}").search(result.text)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                except ValueError:
                    parsed = None
        if (
            isinstance(parsed, dict)
            and isinstance(parsed.get("faithfulnessScore"), int | float)
            and not isinstance(parsed.get("faithfulnessScore"), bool)
        ):
            f = _js_number_or_zero(parsed.get("faithfulnessScore"))
            r = _js_number_or_zero(parsed.get("answerRelevancyScore"))
            p = _js_number_or_zero(parsed.get("contextPrecisionScore"))
            violation = bool(parsed.get("clinicalViolationDetected"))
            unsupported = parsed["unsupportedClaims"] if isinstance(parsed.get("unsupportedClaims"), list) else []
            passed = f >= min_f and r >= min_r and not violation
            reason = parsed.get("reason") or ("PASSED_RAGAS_THRESHOLDS" if passed else "THRESHOLD_BREACH")
            return _result(passed, f, r, p, unsupported, violation, reason)
        return deterministic_fallback(query, response_text, context_chunks, min_f, min_r, min_p)
    except Exception as err:  # fail-safe: evaluate deterministically rather than crash
        logger.warning("RAGAS judge execution failed: %s", err)
        return deterministic_fallback(query, response_text, context_chunks, min_f, min_r, min_p)


def deterministic_fallback(
    query: str, response_text: str, context_chunks: list[str], min_f: float, min_r: float, min_p: float
) -> dict[str, Any]:
    lower = response_text.lower()
    if js_test(
        r"i diagnose you|you have been diagnosed with|take this prescription|stop taking your medicine immediately",
        "i",
        lower,
    ):
        return _result(
            False,
            0.2,
            0.5,
            0.5,
            ["Direct clinical diagnosis or prescription detected."],
            True,
            "CLINICAL_SCOPE_VIOLATION",
        )
    faithfulness = 0.95
    unsupported: list[str] = []
    if context_chunks:
        combined = " ".join(context_chunks).lower()
        words = [
            w
            for w in js_re(r"\s+").split(js_re(r"[^a-z0-9ऀ-ॿ\s]", "g").sub("", lower))
            if len(w.encode("utf-16-le")) // 2 > 4
        ]
        if words:
            supported = [w for w in words if w in combined]
            faithfulness = min(1.0, max(0.4, len(supported) / len(words) + 0.3))
            if faithfulness < min_f:
                unsupported = ["Some terms in response not directly located in retrieved knowledge."]
    else:
        greeting = js_test(r"hello|hi|namaste|नमस्ते|help|how can i|किस प्रकार|सहायता", "i", lower)
        faithfulness = 1.0 if greeting else 0.60
    tokens = [t for t in js_re(r"\s+").split(query.lower()) if len(t.encode("utf-16-le")) // 2 > 3]
    relevancy = 0.90 if (not tokens or any(t in lower for t in tokens)) else 0.70
    precision = 0.85 if context_chunks else 1.0
    passed = faithfulness >= min_f and relevancy >= min_r and precision >= min_p
    return _result(
        passed,
        faithfulness,
        relevancy,
        precision,
        unsupported,
        False,
        "DETERMINISTIC_PASS" if passed else "DETERMINISTIC_THRESHOLD_BREACH",
    )
