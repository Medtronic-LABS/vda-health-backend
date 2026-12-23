"""src/schemes/scheme-availability.service.spec.ts, second case (the first is tests/unit/test_group2.py::
test_scheme_state_filter_sql). It exercises AiOrchestratorService.scopedSchemeFacts, ported as
app.modules.chat.orchestrator_rules.scoped_scheme_facts."""

from __future__ import annotations

from app.modules.chat.orchestrator_rules import scoped_scheme_facts


def test_does_not_truncate_the_structured_source_inventory_for_availability() -> None:
    facts = scoped_scheme_facts(
        [{"name": f"Scheme {c}", "geographyScope": "STATE", "state": "STATE_A"} for c in "ABCD"],
        "SCHEME_AVAILABILITY",
    )
    for c in "ABCD":
        assert f"Scheme: Scheme {c}" in facts
