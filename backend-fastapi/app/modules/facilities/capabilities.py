"""Synthetic per-facility service capabilities for demos (src/facilities/facility-demo-capabilities.loader.ts).
Only used when a search filters by serviceIphsLevels (chat facility answers)."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("FacilityDemoCapabilitiesLoader")
DIR = Path(__file__).resolve().parents[2] / "data" / "facility-capabilities"
_cache: dict[str, list[dict[str, Any]]] = {}


def enabled() -> bool:
    setting = os.environ.get("FACILITY_DEMO_CAPABILITIES_ENABLED")
    if setting == "false":
        return False
    if setting == "true":
        return True
    from app.core.config import get_settings

    return get_settings().node_env != "production"


def _filename(state: str) -> str:
    s = state.strip().lower()
    if s == "haryana":
        return "haryana"
    if s.startswith("himachal"):
        return "himachal-pradesh"
    if s in ("delhi", "punjab"):
        return s
    return re.sub(r"\s+", "-", s)


def for_state(state: str | None) -> list[dict[str, Any]]:
    if not enabled() or not state:
        return []
    name = _filename(state)
    if not name:
        return []
    if name not in _cache:
        _cache[name] = _load(name)
    return _cache[name]


def _load(name: str) -> list[dict[str, Any]]:
    path = DIR / f"{name}.json"
    if not path.exists():
        logger.debug("No JSON capability dataset found for state: %s", name)
        return []
    try:
        parsed = json.loads(path.read_text("utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse JSON capability dataset for %s: %s", name, exc)
        return []
    meta = parsed.get("dataset") or {}
    out = []
    for f in parsed.get("facilities") or []:
        for s in f.get("services") or []:
            level = f.get("iphsLevel") or "UNKNOWN"
            out.append(
                {
                    "facilityId": f.get("facilityId"),
                    "state": (f.get("state") or "HARYANA").upper(),
                    "district": (f.get("district") or "FARIDABAD").upper(),
                    "areaLocality": f.get("areaLocality") or None,
                    "serviceCode": s.get("code"),
                    "serviceName": s.get("name"),
                    "availability": s.get("availability") or "AVAILABLE",
                    "sourceType": meta.get("sourceType") or "MANUAL_DEMO_MAPPING",
                    "source": meta.get("source") or "VDA Pilot Facility Mapping",
                    "verified": meta.get("verified", False) if meta.get("verified") is not None else False,
                    "demoOnly": meta.get("demoOnly", True) if meta.get("demoOnly") is not None else True,
                    "iphsLevel": level,
                    "classificationBasis": f"MANUAL_DEMO_LEVEL_ALIGNMENT:{level};NOT_REAL_WORLD_VERIFIED",
                    "active": True,
                }
            )
    logger.info("Loaded %s JSON demo capabilities for state %s", len(out), name)
    return out
