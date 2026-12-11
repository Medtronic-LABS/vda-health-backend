"""Group 6: detectIdentityMismatch (129 inputs x 5 profile names, 66 mismatches) and scopedSchemeFacts (10 scopes)
against the OLD compiled class's private methods. Fixture made in Node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.jsjson import js_stringify
from app.modules.chat.orchestrator_rules import detect_identity_mismatch, scoped_scheme_facts

DATA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "orchestrator_rules_old_backend.json").read_text(
        encoding="utf-8"
    )
)
INP, EXP = DATA["inputs"], DATA["expected"]
SCOPES = [None, "SCHEME_OVERVIEW", "SCHEME_AVAILABILITY", "SCHEME_ELIGIBILITY", "SCHEME_DOCUMENTS",
          "SCHEME_APPLICATION", "SCHEME_BENEFITS", "SCHEME_COMPARISON", "SCHEME_FACILITY", "SCHEME_UNKNOWN"]  # fmt: skip


def test_detect_identity_mismatch() -> None:
    got = [[json.loads(js_stringify(detect_identity_mismatch(q, n))) for n in INP["names"]] for q in INP["qs"]]
    assert got == EXP["id"]


def test_scoped_scheme_facts() -> None:
    assert [scoped_scheme_facts(INP["schemes"], s) for s in SCOPES] == EXP["facts"]
