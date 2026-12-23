"""Closed-vocabulary facility service matching, ported from src/facilities/facility-service-matcher.ts.
IPHS overlay services are standards, not proof of a facility's capability, so they are never used here."""

from __future__ import annotations

import re
from typing import Any


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def _values(result: dict[str, Any]) -> list[Any]:
    f = result["facility"]
    demo = [v for c in result.get("demoCapabilities", []) for v in (c.get("serviceCode"), c.get("serviceName"))]
    if isinstance(f, dict):  # transient directory results (orchestrator) use the entity's JSON field names
        return [*(f.get("supportedServices") or []), *(f.get("specialityCodes") or []), *demo]
    return [*(f.supported_services or []), *(f.speciality_codes or []), *demo]


def collect_source_values(results: list[dict[str, Any]], limit: int = 200) -> list[str]:
    values: dict[str, str] = {}
    for r in results:
        for v in _values(r):
            if not isinstance(v, str) or not v.strip():
                continue
            values.setdefault(_norm(v), v.strip())
            if len(values) >= limit:
                return list(values.values())
    return list(values.values())


def match_source_values(requested: list[str], source_values: list[str]) -> list[str]:
    terms = {_norm(t) for t in requested if t}
    return [v for v in source_values if _norm(v) in terms]


def filter_by_source_values(results: list[dict[str, Any]], verified: list[str]) -> list[dict[str, Any]]:
    ok = {_norm(v) for v in verified}
    if not ok:
        return []
    return [r for r in results if any(isinstance(v, str) and _norm(v) in ok for v in _values(r))]


def prioritize_candidates(results: list[dict[str, Any]], verified: list[str]) -> list[dict[str, Any]]:
    if not verified:
        return list(results)
    matched = {id(r["facility"]) for r in filter_by_source_values(results, verified)}
    return [r for r in results if id(r["facility"]) in matched] + [
        r for r in results if id(r["facility"]) not in matched
    ]
