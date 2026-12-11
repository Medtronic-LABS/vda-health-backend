"""Group 6: the orchestrator's content builders and prescription-question resolution against the OLD compiled
class's own private methods (called on Object.create(AiOrchestratorService.prototype) in Node): 1,704 resolutions
(4 prescription contexts x 142 questions x 3 languages), 46 direct answers, 2,520 clinical deflections, 27 others."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.jsjson import js_stringify
from app.modules.chat import orchestrator_content as oc

DATA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "orchestrator_content_old_backend.json").read_text(
        encoding="utf-8"
    )
)
INP, EXP = DATA["inputs"], DATA["expected"]


def _j(value: Any) -> Any:
    return json.loads(js_stringify(value))


def test_resolve_prescription_context_question() -> None:
    got = [
        _j(oc.resolve_prescription_context_question(c, q, lang))
        for c in INP["ctxs"]
        for q in INP["qs"]
        for lang in ("hi", "en", "hi-IN")
    ]
    assert got == EXP["resolve"]


def test_prescription_context_direct_content() -> None:
    got = []
    for c in [c for c in INP["ctxs"] if c]:
        for lang in ("hi", "en"):
            resolutions = [{"kind": "MEDICINE_LIST"}, {"kind": "INVESTIGATION_LIST"}, {"kind": "REMINDER_FACT"}]
            resolutions += [{"kind": "MEDICINE_FACT", "medicine": m} for m in c["medicines"]]
            resolutions += [{"kind": "REMINDER_FACT", "medicine": m} for m in c["medicines"]]
            got += [_j(oc.prescription_context_direct_content(c, r, lang)) for r in resolutions]
    assert got == EXP["direct"]


def test_clinical_deflection_content() -> None:
    got = [
        _j(oc.clinical_deflection_content(lang, emergency, decision, q))
        for lang in ("hi", "en", "hi-IN")
        for emergency in (False, True)
        for decision in ("DOSE", "CHANGE", "STOP_ALL", "MEDICINE", "SIDE_EFFECT", "STILL_HIGH", "GENERAL")
        for q in INP["qs"][:60]
    ]
    assert got == EXP["deflect"]


def test_other_content() -> None:
    got: list[Any] = [
        _j(
            [
                oc.triage_content(lang),
                oc.out_of_scope_content(lang),
                *[oc.unmatched_prescription_content(c, lang) for c in INP["ctxs"]],
            ]
        )
        for lang in ("hi", "en", "en-IN")
    ]
    for hindi in (True, False):
        for replace in (True, False):
            for senior in (True, False):
                for content in (
                    {"summary": "x"},
                    {"summary": "y", "sections": [{"body": "b"}]},
                    {"summary": "z", "sections": [{"title": "t"}, None]},
                ):
                    got.append(_j(oc.with_both_card_application_routes(content, hindi, replace, senior)))
    assert got == EXP["misc"]
