"""Group 6: IntentClassifierService against the OLD compiled classifier. For each of the 69 recorded Gemini
classification replies (x3 language settings) both classifiers received the same model text; the resulting
IntentMetadata (category, authority, requirements, planner output, language) must be identical.
Fixture: tests/fixtures/intent_classifier_old_backend.json (old dist/ run in Node with a stubbed generate())."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from app.core.jsjson import js_stringify
from app.integrations import ai
from app.integrations.ai import GenerateResult, parse_structured_json
from app.modules.chat import intents

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "intent_classifier_old_backend.json").read_text(
        encoding="utf-8"
    )
)


class _NoDb:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


@pytest.mark.parametrize("item", CASES, ids=lambda i: f"{i['case']['lang']}:{i['case']['query'][:40]}")
async def test_intent_classifier_matches_old_backend(item: dict[str, Any]) -> None:
    c = item["case"]

    async def fake_generate(self: Any, prompt: str, options: Any = None) -> GenerateResult:
        text = c["modelText"]
        return GenerateResult(
            text=text, json=parse_structured_json(text) if text else None, provider="gemini", model="m"
        )

    async def no_audit(*args: Any, **kwargs: Any) -> None:
        return None

    with (
        mock.patch.object(ai.GeminiProvider, "generate", fake_generate),
        mock.patch.object(intents, "ai_provider", lambda: ai.GeminiProvider()),
        mock.patch.object(intents, "log_event", no_audit),
        mock.patch("app.core.db.sessionmaker", lambda: lambda: _NoDb()),
    ):
        meta = await intents.IntentClassifierService().classify_intent(c["query"], c["lang"], "c", c["context"])
    got = json.loads(js_stringify({k: v for k, v in meta.items() if k != "_usage"}))
    assert got == item["expected"]
