"""Group 6, safety layer: the new safety gate and PII redaction against results recorded from the OLD backend's own
compiled classes (DevelopmentSafetyGate, DevelopmentPiiProtectionService) on the same inputs.

Fixtures (tests/fixtures/*_old_backend.json) were produced by running the old dist/ modules in Node on every chat
input in the golden set, the 79 replay questions (with language unset, 'hi' and 'en'), spec inputs and edge cases.
Every field must match: status, rule, severity, language and the exact patient-safe message.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.modules.safety.gate import evaluate_safety
from app.modules.safety.pii import sanitize_text

FIX = Path(__file__).resolve().parents[1] / "fixtures"
SAFETY: list[dict[str, Any]] = json.loads((FIX / "safety_gate_old_backend.json").read_text(encoding="utf-8"))
PII: list[dict[str, Any]] = json.loads((FIX / "pii_old_backend.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", SAFETY, ids=lambda c: f"{c['input']['lang']}:{c['input']['text'][:40]}")
def test_safety_gate_matches_old_backend(case: dict[str, Any]) -> None:
    got = evaluate_safety(case["input"]["text"], "c", case["input"]["lang"]).to_dict()
    assert got == case["expected"]


def test_safety_fixture_covers_every_outcome() -> None:
    statuses = {c["expected"]["status"] for c in SAFETY}
    assert statuses == {"SAFE", "ESCALATION_REQUIRED", "WITHHOLD", "INVALID_INPUT"}
    rules = {c["expected"]["ruleId"] for c in SAFETY}
    assert {"EMERGENCY_01", "SELF_HARM_01", "MEDICATION_01", "INVALID_INPUT_01"} <= rules


@pytest.mark.parametrize("case", PII, ids=lambda c: c["input"][:40])
def test_pii_redaction_matches_old_backend(case: dict[str, Any]) -> None:
    assert sanitize_text(case["input"]).to_dict() == case["expected"]
