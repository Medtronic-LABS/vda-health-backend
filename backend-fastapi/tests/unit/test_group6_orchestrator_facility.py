"""Group 6: facilityContent (960 cases), iphs2022Evidence and directoryFacilityResults against the OLD compiled
class's own private methods. Fixture made in Node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.jsjson import js_stringify
from app.modules.chat import orchestrator_facility as of

DATA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "orchestrator_facility_old_backend.json").read_text(
        encoding="utf-8"
    )
)
INP, EXP = DATA["inputs"], DATA["expected"]


def _j(value: Any) -> Any:
    return json.loads(js_stringify(value))


def test_facility_content() -> None:
    got = [
        _j(of.facility_content(c["results"], c["loc"], c["lang"], c["scheme"], c["emergency"], c["service"], c["gov"]))
        for c in INP["cases"]
    ]
    assert got == EXP["content"]


def test_iphs2022_evidence() -> None:
    assert [_j(of.iphs2022_evidence(e["result"], e["terms"])) for e in INP["ev"]] == EXP["ev"]


def test_directory_facility_results() -> None:
    got = _j(of.directory_facility_results(INP["dirs"], {"version": "nha-2026", "source": "NHA dir"}))
    assert got == EXP["dir"]
