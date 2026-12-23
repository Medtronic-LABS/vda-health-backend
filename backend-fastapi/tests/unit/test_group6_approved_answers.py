"""Group 6: approved-answer topic detection and the BMI answer against the OLD compiled module on 170 inputs
(every chat input in the golden set, the spec's examples, weight/BMI phrasings). Fixture made in Node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.jsregex import js_test
from app.modules.chat.approved_answers import DIALYSIS_QUESTION, approved_answer_topic, bmi_answer

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "approved_answers_old_backend.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("item", CASES, ids=lambda i: i["input"][:40])
def test_approved_answers_match_old_backend(item: dict[str, Any]) -> None:
    text = item["input"]
    got = {
        "topic": approved_answer_topic(text),
        "bmi": bmi_answer(text),
        "dialysis": js_test(DIALYSIS_QUESTION[0], DIALYSIS_QUESTION[1], text),
    }
    assert got == item["expected"]
