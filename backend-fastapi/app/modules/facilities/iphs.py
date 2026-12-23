"""IPHS 2022 classification from an explicit source facility type. Ported from src/facilities/iphs-classification.ts.
Facility names are never evidence; only hospitalType and emergencyAvailable are read."""

from __future__ import annotations

import re
from typing import Any

IPHS_SOURCE = "IPHS 2022"
IPHS_OVERLAY_STATES = ("HARYANA", "HIMACHAL_PRADESH")
_HYPHEN_RUN = re.compile(r"[\s-]+")


def _normalize(value: str | None) -> str:
    s = (value or "").strip().upper()
    s = re.sub(r"[._/]+", " ", s)
    # Same result as re.sub(r"\s*-\s*", "-", s): in each run of whitespace and hyphens that has a hyphen, drop the
    # whitespace. Written this way so a long run of whitespace cannot make the regex backtrack.
    s = _HYPHEN_RUN.sub(lambda m: "-" * m.group().count("-") if "-" in m.group() else m.group(), s)
    return re.sub(r"\s+", " ", s)


_TABLE: list[tuple[tuple[str, ...], str, str, str]] = [
    (("HWC-SHC", "SHC", "SUB HEALTH CENTRE", "SUB-HEALTH CENTRE"), "HWC_SHC", "HWC_SHC", "PRIMARY"),
    (("UHWC", "URBAN HEALTH AND WELLNESS CENTRE"), "HWC_SHC", "UHWC", "PRIMARY"),
    (("HWC-PHC", "PHC", "PRIMARY HEALTH CENTRE"), "HWC_PHC", "HWC_PHC", "PRIMARY"),
    (("HWC-UPHC", "UPHC", "URBAN PRIMARY HEALTH CENTRE"), "HWC_PHC", "HWC_UPHC", "PRIMARY"),
    (("FRU CHC", "FRU-CHC", "FRU UCHC", "FRU-UCHC"), "CHC", "FRU_CHC", "SECONDARY"),
    (("NON-FRU CHC", "NON FRU CHC"), "CHC", "NON_FRU_CHC", "SECONDARY"),
    (("CHC", "UCHC", "COMMUNITY HEALTH CENTRE"), "CHC", "CHC_NOT_SUBCLASSIFIED", "SECONDARY"),
    (("SDH", "SUB DISTRICT HOSPITAL", "SUB-DISTRICT HOSPITAL"), "SDH", "SDH", "SECONDARY"),
    (("DH", "DISTRICT HOSPITAL"), "DH", "DH", "DISTRICT"),
]


def classify(hospital_type: str | None, emergency_available: bool | None) -> dict[str, Any]:
    source_type = _normalize(hospital_type)
    level, classification, referral = "UNKNOWN", "UNKNOWN", "UNKNOWN"
    for names, lv, cls, ref in _TABLE:
        if source_type in names:
            level, classification, referral = lv, cls, ref
            break
    emergency = (
        "SOURCE_REPORTED_CAPABLE"
        if emergency_available is True
        else "SOURCE_REPORTED_NOT_CAPABLE"
        if emergency_available is False
        else "UNKNOWN"
    )
    return {
        "iphsLevel": level,
        "iphsClassification": classification,
        "referralLevel": referral,
        "emergencyCapability": emergency,
        "classificationBasis": f"hospitalType:{source_type}" if source_type else None,
    }


def supports_overlay(state: str | None) -> bool:
    return _normalize(state).replace(" ", "_") in IPHS_OVERLAY_STATES
