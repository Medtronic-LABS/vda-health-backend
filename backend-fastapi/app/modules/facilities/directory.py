"""Read-only NHA PM-JAY facility directory for the Faridabad pilot (src/facilities/facility-directory.loader.ts).
Loaded once from app/data; never written to the database."""

from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path
from typing import Any

from app.core.jstext import locale_key

logger = logging.getLogger("FacilityDirectoryLoader")
DIRECTORY_ID = "haryana-faridabad-pmjay-facilities"
PATH = Path(__file__).resolve().parents[2] / "data" / "facility-directories" / f"{DIRECTORY_ID}.json"
IPHS_LEVELS = {"HWC_SHC", "HWC_PHC", "CHC", "SDH", "DH", "UNKNOWN"}

_loaded: dict[str, Any] | None = None


def _norm(value: str | None) -> str | None:
    return value.strip().upper() or None if isinstance(value, str) else None


def _ownership(value: str | None) -> str | None:
    n = _norm(value)
    if not n:
        return None
    if n in ("PUBLIC", "GOVERNMENT", "GOI"):
        return "GOVERNMENT"
    return "PRIVATE" if n == "PRIVATE" else None


def _scheme(value: str | None) -> str | None:
    n = _norm(value)
    return re.sub(r"[\s-]+", "", n) or None if n else None


def _validate(f: dict[str, Any], index: int) -> dict[str, Any]:
    def required(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid {field} at facility index {index}")
        return value.strip()

    def optional(value: Any) -> str | None:
        return value.strip() if isinstance(value, str) and value.strip() else None

    def coordinate(value: Any) -> float | None:
        return (
            value if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) else None
        )

    ownership = required(f.get("ownership"), "ownership").upper()
    if ownership not in ("GOVERNMENT", "PRIVATE"):
        raise ValueError(f"Invalid ownership at facility index {index}")
    level = required(f.get("iphsLevel"), "iphsLevel").upper()
    if level not in IPHS_LEVELS:
        raise ValueError(f"Invalid iphsLevel at facility index {index}")
    loc: dict[str, Any] = f["location"] if isinstance(f.get("location"), dict) else {}
    specialities = f.get("specialities")
    return {
        "facilityId": required(f.get("facilityId"), "facilityId"),
        "name": required(f.get("name"), "name"),
        "facilityType": required(f.get("facilityType"), "facilityType"),
        "ownership": ownership,
        "address": optional(f.get("address")),
        "city": optional(f.get("city")),
        "district": required(f.get("district"), "district"),
        "state": required(f.get("state"), "state"),
        "country": optional(f.get("country")),
        "contact": optional(f.get("contact")),
        "scheme": optional(f.get("scheme")),
        "iphsLevel": level,
        "specialities": [s for s in specialities if isinstance(s, str) and s.strip()]
        if isinstance(specialities, list)
        else [],
        "latitude": coordinate(loc.get("latitude")),
        "longitude": coordinate(loc.get("longitude")),
        # PLACE: the facility itself is on the map; AREA: only its village, sector or road (dataset.coordinates)
        "locationAccuracy": loc.get("accuracy") if loc.get("accuracy") in ("PLACE", "AREA") else None,
    }


def _directory() -> dict[str, Any] | None:
    global _loaded
    if _loaded is not None:
        return _loaded
    if not PATH.exists():
        logger.warning("Faridabad NHA facility directory was not found.")
        return None
    try:
        parsed = json.loads(PATH.read_text("utf-8"))
        ds = parsed.get("dataset") if isinstance(parsed, dict) else None
        if (
            not isinstance(parsed.get("schemaVersion"), str)
            or not isinstance(ds, dict)
            or ds.get("id") != DIRECTORY_ID
            or not isinstance(ds.get("source"), str)
            or not isinstance(parsed.get("facilities"), list)
        ):
            raise ValueError("Unexpected directory structure")
        facilities = [_validate(f if isinstance(f, dict) else {}, i) for i, f in enumerate(parsed["facilities"])]
        _loaded = {"version": parsed["schemaVersion"], "source": ds["source"], "facilities": facilities}
        logger.info("Loaded %s NHA Faridabad facilities.", len(facilities))
        return _loaded
    except Exception as exc:
        logger.warning("Unable to load Faridabad NHA facility directory: %s", exc)
        return None


def source() -> dict[str, str] | None:
    d = _directory()
    return {"version": d["version"], "source": d["source"]} if d else None


def find(
    state: str | None = None,
    district: str | None = None,
    ownership: str | None = None,
    prefer_ownership: str | None = None,
    iphs_levels: list[str] | None = None,
    facility_id: str | None = None,
    scheme: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    d = _directory()
    if not d:
        return []
    st, di = _norm(state), _norm(district)
    own, pref = _ownership(ownership), _ownership(prefer_ownership)
    levels = {lv for lv in (iphs_levels or []) if lv != "UNKNOWN"}
    sch = _scheme(scheme)
    lim = min(max(limit or 50, 1), 50)
    rows = [
        f
        for f in d["facilities"]
        if (not st or _norm(f["state"]) == st)
        and (not di or _norm(f["district"]) == di)
        and (not own or f["ownership"] == own)
        and (not facility_id or f["facilityId"] == facility_id)
        and (not sch or _scheme(f["scheme"]) == sch)
        and (not levels or (f["iphsLevel"] != "UNKNOWN" and f["iphsLevel"] in levels))
    ]
    rows.sort(key=lambda f: (0 if f["ownership"] == pref else 1, locale_key(f["name"])))
    return rows[:lim]
