"""Regexes that run on uploaded or imported text must not backtrack on long whitespace runs.

The NestJS versions of these patterns took seconds per line on inputs like "Glucose: 95" followed by many tabs (and
the Himachal state pattern grew exponentially). The rewritten patterns match exactly the same strings.
"""

import time
from collections.abc import Callable
from typing import Any

from app.modules.facilities.search import normalize_state
from app.modules.reports import service
from app.modules.reports.service import facts_from_text_layer

TABS = "\t" * 5000


def _fast(fn: Callable[..., Any], *args: Any) -> None:
    start = time.perf_counter()
    fn(*args)
    assert time.perf_counter() - start < 0.5


def test_report_patterns_are_linear_on_tabs() -> None:
    _fast(service.NUMERIC_TAIL.match, TABS + "x")
    _fast(service._CANDIDATE.match, "Glucose" + TABS + "x")
    _fast(service._QUALITATIVE.match, "HIV" + TABS + "x")


def test_crafted_report_text_parses_quickly() -> None:
    line = "Glucose: 95" + "\t" * 140 + "x"
    _fast(facts_from_text_layer, "\n".join([line] * 250), None)


def test_state_pattern_is_linear_on_tabs() -> None:
    _fast(normalize_state, "himachal" + TABS + "x")


def test_patterns_still_match_as_before() -> None:
    tail = service.NUMERIC_TAIL.match(" mg/dL  high 70 - 100 ")
    assert tail is not None and tail.groups() == ("mg/dL", "high", "70 - 100", None)
    candidate = service._CANDIDATE.match("Glucose :\t95 mg/dL")
    assert candidate is not None and candidate.groups() == ("Glucose", "95", " mg/dL")
    qualitative = service._QUALITATIVE.match("HIV: non-reactive")
    assert qualitative is not None and qualitative.group(1) == "HIV"
    assert normalize_state("Himachal - Pradesh") == normalize_state("Himachal Pradesh")


def test_facility_type_normalisation_is_linear_and_unchanged() -> None:
    from app.modules.facilities.iphs import _normalize, classify

    _fast(_normalize, "CHC" + "\t" * 200_000 + "x")
    assert _normalize(" fru  -  chc ") == "FRU-CHC"
    assert _normalize("hwc - - shc") == "HWC--SHC"
    assert _normalize("sub  health\tcentre") == "SUB HEALTH CENTRE"
    assert classify("Non - FRU CHC", None) == classify("NON-FRU CHC", None)
