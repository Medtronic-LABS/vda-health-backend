"""Group 6: the RAGAS answer judge against the OLD compiled service on 528 cases (recorded questions and answers,
with/without knowledge chunks, x7 judge replies: pass, threshold breach, clinical violation, JSON inside prose,
wrong types, non-JSON and empty, the last two taking the deterministic fallback). Fixture made in Node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from app.core.jsjson import js_stringify
from app.integrations import ai
from app.integrations.ai import GenerateResult, parse_structured_json
from app.modules.chat import verification

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "verification_old_backend.json").read_text(encoding="utf-8")
)


class _Thresholds:
    ragas_threshold_faithfulness = 0.9
    ragas_threshold_answer_relevancy = 0.85
    ragas_threshold_context_precision = 0.8


@pytest.mark.parametrize("item", CASES, ids=lambda i: f"{i['case']['modelText'][:20]}:{i['case']['query'][:20]}")
async def test_judge_matches_old_backend(item: dict[str, Any]) -> None:
    c = item["case"]

    async def gen(self: Any, prompt: str, options: Any = None) -> GenerateResult:
        text = c["modelText"]
        return GenerateResult(
            text=text, json=parse_structured_json(text) if text else None, provider="gemini", model="m"
        )

    with (
        mock.patch.object(ai.GeminiProvider, "generate", gen),
        mock.patch.object(verification, "ai_provider", lambda: ai.GeminiProvider()),
        mock.patch.object(verification, "get_settings", lambda: _Thresholds()),
    ):
        got = await verification.evaluate_turn(c["query"], c["response"], c["chunks"], "c")
    assert json.loads(js_stringify(got)) == item["expected"]
