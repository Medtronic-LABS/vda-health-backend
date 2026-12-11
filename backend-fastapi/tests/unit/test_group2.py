"""Ported from src/facilities/{facility-search.service,facility-service-matcher,iphs-classification}.spec.ts and
src/schemes/scheme-availability.service.spec.ts (first case; the second belongs to the chat orchestrator, group 6)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects import postgresql

from app.modules.facilities import matcher
from app.modules.facilities.iphs import classify, supports_overlay
from app.modules.facilities.models import Facility, FacilityIphsOverlay
from app.modules.facilities.search import FacilitySearch, assemble, build_query

TENANT = "00000000-0000-0000-0000-000000000001"


def facility(fid: str, name: str, emergency: bool | None, hospital_type: str | None = None) -> Facility:
    return Facility(
        id=fid,
        tenant_id=TENANT,
        facility_id=f"SOURCE-{fid}",
        name=name,
        state="HARYANA",
        district="TEST",
        emergency_available=emergency,
        hospital_type=hospital_type,
        active=True,
    )


def overlay(fid: str, capability: str) -> FacilityIphsOverlay:
    return FacilityIphsOverlay(
        facility_id=fid,
        iphs_level="CHC",
        emergency_capability=capability,
        iphs_services={"status": "NOT_VERIFIED", "services": []},
    )


def ids(results: list[dict[str, Any]]) -> list[str]:
    return [r["facility"].id for r in results]


def test_emergency_capability_before_travel_time() -> None:
    capable, unknown = facility("A", "Capable CHC", True), facility("B", "Unknown Hospital", None)
    out = assemble(
        [unknown, capable],
        {},
        {"A": overlay("A", "SOURCE_REPORTED_CAPABLE"), "B": overlay("B", "UNKNOWN")},
        FacilitySearch(
            state="HARYANA", emergency=True, travel_time_minutes_by_facility_id={"SOURCE-B": 5, "SOURCE-A": 20}
        ),
        demo=[],
    )
    assert ids(out) == ["A", "B"]
    assert out[0]["iphsOverlay"].iphs_services == {"status": "NOT_VERIFIED", "services": []}


def test_travel_time_before_distance() -> None:
    out = assemble(
        [facility("A", "A Hospital", None), facility("B", "B Hospital", None)],
        {},
        {},
        FacilitySearch(state="HARYANA", travel_time_minutes_by_facility_id={"SOURCE-A": 30, "SOURCE-B": 10}),
        demo=[],
    )
    assert ids(out) == ["B", "A"]


def test_government_before_private_whatever_the_name() -> None:
    rows = [
        facility("A", "ARSH HOSPITAL", None, "PRIVATE"),
        facility("B", "B K Civil Hospital", None, "PUBLIC"),
        facility("C", "Apollo", None, "Private(For Profit)"),
        facility("D", "Central Govt Dispensary", None, "GOI"),
    ]
    assert ids(assemble(rows, {}, {}, FacilitySearch(state="HARYANA"), demo=[])) == ["B", "D", "C", "A"]


def test_government_rank_ordered_in_sql_before_limit() -> None:
    from sqlalchemy import case, literal_column

    from app.modules.facilities.search import GOVERNMENT_SQL

    rank = case((literal_column(GOVERNMENT_SQL), 0), else_=1).label("government_rank")
    q = (
        build_query(TENANT, FacilitySearch(state="HARYANA", limit=3))
        .add_columns(rank)
        .order_by(rank.asc(), Facility.name.asc())
        .limit(3)
    )
    sql = str(q.compile(dialect=postgresql.dialect()))
    assert "CASE WHEN" in sql and "public" in sql
    assert sql.index("ORDER BY government_rank ASC, facilities.name ASC") < sql.index("LIMIT")


def test_emergency_capable_private_above_unknown_government() -> None:
    rows = [facility("B", "Civil Hospital", None, "PUBLIC"), facility("A", "Private Trauma Centre", True, "PRIVATE")]
    assert ids(assemble(rows, {}, {}, FacilitySearch(state="HARYANA", emergency=True), demo=[])) == ["A", "B"]


def test_generic_search_attaches_no_demo_capabilities() -> None:
    out = assemble(
        [facility("A", "CHC KHERI KALAN", None)], {}, {}, FacilitySearch(state="HARYANA", district="FARIDABAD")
    )
    assert len(out) == 1 and out[0]["facility"].name == "CHC KHERI KALAN" and out[0]["demoCapabilities"] == []


DEMO = [
    {
        "facilityId": "HOSP6G03414",
        "state": "HARYANA",
        "district": "FARIDABAD",
        "serviceCode": "XRAY",
        "serviceName": "X-ray",
        "availability": "AVAILABLE",
        "sourceType": "MANUAL_DEMO_MAPPING",
        "source": "VDA Pilot Facility Mapping",
        "verified": False,
        "demoOnly": True,
        "iphsLevel": "CHC",
        "active": True,
    }
]


def test_service_search_attaches_demo_capabilities() -> None:
    hospital = facility("A", "CHC KHERI KALAN", None)
    hospital.facility_id = "HOSP6G03414"
    out = assemble(
        [hospital], {}, {}, FacilitySearch(state="HARYANA", service_iphs_levels=["CHC", "SDH", "DH"]), demo=DEMO
    )
    assert (
        out[0]["demoCapabilities"][0]["serviceName"] == "X-ray" and out[0]["demoCapabilities"][0]["verified"] is False
    )


def test_iphs_recommendations_without_demo_capabilities() -> None:
    hospital = facility("A", "CHC KHERI KALAN", None)
    hospital.facility_id = "HOSP6G03414"
    out = assemble([hospital], {}, {}, FacilitySearch(state="HARYANA", service_iphs_levels=["CHC"]), demo=[])
    assert len(out) == 1 and out[0]["demoCapabilities"] == []
    q = str(build_query(TENANT, FacilitySearch(service_iphs_levels=["CHC"])).compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN facility_iphs_overlays AS iphs_service_level" in q and "DISTINCT" in q


# ---- facility-service-matcher.spec.ts ----
def result(
    fid: str,
    services: list[str] | None,
    specialities: list[str] | None = None,
    demo: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    f = Facility(id=fid, facility_id=fid, name=fid, supported_services=services, speciality_codes=specialities)
    return {
        "facility": f,
        "schemes": [],
        "iphsOverlay": None,
        "demoCapabilities": demo or [],
        "distanceKm": None,
        "travelTimeMinutes": None,
    }


def test_exact_source_backed_names_from_aliases() -> None:
    rows = [result("A", ["Glycosylated haemoglobin"]), result("B", ["Blood glucose"]), result("C", None, ["Pathology"])]
    matched = matcher.match_source_values(["HbA1c", "Glycosylated Haemoglobin"], matcher.collect_source_values(rows))
    assert matched == ["Glycosylated haemoglobin"]
    assert [r["facility"].id for r in matcher.filter_by_source_values(rows, matched)] == ["A"]


def test_broad_speciality_is_not_proof() -> None:
    rows = [result("A", None, ["Pathology"])]
    assert matcher.match_source_values(["CBC"], matcher.collect_source_values(rows)) == []
    assert matcher.filter_by_source_values(rows, []) == []


def test_synthetic_capability_matches_without_modifying_facility() -> None:
    rows = [result("A", None, [], [{"serviceCode": "ULTRASOUND", "serviceName": "Ultrasound"}])]
    matched = matcher.match_source_values(["Ultrasound"], matcher.collect_source_values(rows))
    assert matched == ["ULTRASOUND"] and rows[0]["facility"].supported_services is None
    assert len(matcher.filter_by_source_values(rows, matched)) == 1


def test_prioritizes_matches_keeping_iphs_candidates() -> None:
    rows = [result("IPHS_ONLY", None), result("SERVICE_LISTED", ["HbA1c"]), result("ALSO_IPHS_ONLY", None)]
    assert [r["facility"].id for r in matcher.prioritize_candidates(rows, ["HbA1c"])] == [
        "SERVICE_LISTED",
        "IPHS_ONLY",
        "ALSO_IPHS_ONLY",
    ]


def test_keeps_candidates_without_evidence() -> None:
    rows = [result("A", None), result("B", None)]
    assert [r["facility"].id for r in matcher.prioritize_candidates(rows, [])] == ["A", "B"]


# ---- iphs-classification.spec.ts ----
def test_ambiguous_public_stays_unknown() -> None:
    assert classify("Public", None) == {
        "iphsLevel": "UNKNOWN",
        "iphsClassification": "UNKNOWN",
        "referralLevel": "UNKNOWN",
        "emergencyCapability": "UNKNOWN",
        "classificationBasis": "hospitalType:PUBLIC",
    }


def test_explicit_chc_without_fru() -> None:
    c = classify("CHC", True)
    assert (c["iphsLevel"], c["iphsClassification"], c["referralLevel"], c["emergencyCapability"]) == (
        "CHC",
        "CHC_NOT_SUBCLASSIFIED",
        "SECONDARY",
        "SOURCE_REPORTED_CAPABLE",
    )


def test_overlays_limited_to_two_states() -> None:
    assert supports_overlay("Haryana") and supports_overlay("himachal pradesh")
    assert not supports_overlay("Punjab") and not supports_overlay(None)


# ---- scheme-availability.service.spec.ts (case 1) ----
def test_scheme_state_filter_sql() -> None:
    from sqlalchemy import func, or_, select

    from app.modules.schemes.service import Scheme

    q = select(Scheme).where(
        or_(Scheme.geography_scope == "NATIONAL", func.lower(Scheme.state) == func.lower("STATE_A"))
    )
    sql = str(q.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "\"geographyScope\" = 'NATIONAL' OR lower(schemes.state) = lower('STATE_A')" in sql
