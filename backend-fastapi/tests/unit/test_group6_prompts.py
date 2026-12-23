"""Group 6: the modular system prompt against the OLD compiled builder for all 576 option combinations
(4 languages x 2 intents x 4 scheme types x 3 requirement lists x clinical flag x 3 prescription modes)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.modules.chat.prompts import build_system_prompt

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "prompt_builder_old_backend.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("item", CASES)
def test_prompt_builder_matches_old_backend(item: dict[str, Any]) -> None:
    assert build_system_prompt(item["o"]) == item["expected"]
