"""Stage 3 modular system prompt. Ported from src/ai/orchestration/modular-prompt.builder.ts.

The fixed instruction text comes from prompt_blocks.json, exported from the old backend's compiled builder (byte-
identical); only the assembly is ported. Verified against all 576 option combinations
(tests/unit/test_group6_prompts.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_B: dict[str, Any] = json.loads((Path(__file__).parent / "prompt_blocks.json").read_text(encoding="utf-8"))


def _lang(language: str) -> str:
    return "hi" if language.startswith("hi") else "en"


def _domain_block(options: dict[str, Any]) -> str:
    rules: list[str] = []
    if options.get("intent") == "GOVERNMENT_SCHEME_QUERY":
        subject = options.get("schemeInformationType") or "SCHEME_OVERVIEW"
        if subject == "SCHEME_OVERVIEW":
            rules.append(_B["scheme"]["overview"])
        elif subject == "SCHEME_UNKNOWN":
            rules.append(_B["scheme"]["unknown"])
        else:
            rules.append(_B["scheme"]["other"].replace("@@SUBJECT@@", subject))
    if options.get("requiresClinicalContext"):
        rules.append(_B["clinical"])
    if options.get("isPrescriptionExplanationTurn"):
        rules.append(_B["rxExplain"])
    if options.get("isPrescriptionContextGenerationTurn"):
        rules.append(_B["rxContext"])
    return "\n".join(rules)


def _contract_block(requirements: list[str] | None) -> str:
    req_list = ", ".join(requirements) if requirements else "STANDARD"
    return str(_B["contract"]).replace("@@REQ@@", req_list)


def build_system_prompt(options: dict[str, Any]) -> str:
    """options: language, intent, schemeInformationType, responseRequirements, requiresClinicalContext,
    isPrescriptionExplanationTurn, isPrescriptionContextGenerationTurn (TS ModularPromptOptions field names)."""
    lang = _lang(options["language"])
    blocks = [
        _B["persona"][lang],
        _B["core"][lang],
        _domain_block(options),
        _contract_block(options.get("responseRequirements")),
    ]
    return "\n".join(b for b in blocks if b)
