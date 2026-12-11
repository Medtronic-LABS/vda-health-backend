"""Group 6: ConversationResponseFormatter against the OLD backend's compiled formatter on every recorded chat answer
(x3 language settings) plus synthetic edge cases. Fixture: tests/fixtures/formatter_old_backend.json (run in Node).
Where the old code throws, the new code must throw too (both are a 500)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.core.jsjson import js_stringify
from app.modules.chat.formatter import ConversationResponseFormatter

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "formatter_old_backend.json").read_text(encoding="utf-8")
)
F = ConversationResponseFormatter()


def _run(fn: Callable[[], Any]) -> Any:
    try:
        return json.loads(js_stringify(fn()))
    except Exception:  # compared only as "it failed"
        return "__error__"


def _expected(value: Any) -> Any:
    return "__error__" if isinstance(value, dict) and "__error__" in value else value


@pytest.mark.parametrize("item", CASES, ids=lambda i: f"{i['case']['intent']}:{i['case']['lang']}")
def test_formatter_matches_old_backend(item: dict[str, Any]) -> None:
    c, expected = item["case"], item["expected"]
    assert _run(lambda: F.normalize_generated_content(c["content"])) == _expected(expected.get("norm"))
    if not isinstance(c["content"], dict):
        return
    got_fmt = _run(
        lambda: F.format_response(
            response_type=c["rtype"],
            content=c["content"],
            intent=c["intent"],
            selected_agent=c["agent"],
            safety_status=c["safety"],
            language=c["lang"],
            input_text=c["input"],
        )
    )
    assert got_fmt == _expected(expected["fmt"])
    assert _run(lambda: F.spoken_text(c["content"])) == _expected(expected["spoken"])
    assert _run(lambda: F.patient_facing_text(c["content"])) == _expected(expected["pft"])
