"""Facility search, ported from src/facilities/facility-search.service.ts.

SQL filters and ordering are reproduced on the same tables, so Postgres decides name order exactly as before
(ORDER BY government_rank, name). In-memory re-sorting (searchWithSchemes) follows compareResults().
"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, and_, case, func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jstext import locale_key
from app.modules.facilities.models import Facility, FacilityIphsOverlay, FacilityScheme

GOVERNMENT_SQL = (
    """(LOWER(facilities."hospitalType") LIKE '%public%' OR LOWER(facilities."hospitalType") LIKE '%government%'"""
    """ OR UPPER(facilities."hospitalType") = 'GOI')"""
)


def is_government(hospital_type: str | None) -> bool:
    return re.search(r"public|government|^goi$", hospital_type or "", re.IGNORECASE) is not None


@dataclass
class FacilitySearch:
    state: str | None = None
    district: str | None = None
    city: str | None = None
    locality: str | None = None
    hospital_type: str | None = None
    pmjay: bool | None = None
    query: str | None = None
    scheme: str | None = None
    speciality: str | None = None
    facility_id: str | None = None
    iphs_level: str | None = None
    iphs_levels: list[str] = field(default_factory=list)
    service_iphs_levels: list[str] = field(default_factory=list)
    referral_level: str | None = None
    referral_levels: list[str] = field(default_factory=list)
    emergency: bool = False
    origin_latitude: float | None = None
    origin_longitude: float | None = None
    travel_time_minutes_by_facility_id: dict[str, float] | None = None
    limit: float | None = None


_HP = re.compile(r"^himachal[\s_-]*(pradesh|pardesh|prdesh)?$", re.IGNORECASE)
_DISTRICTS = {
    "mandi": "Mandi",
    "kangra": "Kangra",
    "solan": "Solan",
    "una": "Una",
    "shimla": "Shimla",
    "kullu": "Kullu",
    "hamirpur": "Hamirpur",
    "bilaspur": "Bilaspur",
    "sirmaur": "Sirmaur",
    "chamba": "Chamba",
    "kinnaur": "Kinnaur",
}


def normalize_state(state: str | None) -> str | None:
    s = (state or "").strip()
    if not s:
        return None
    if _HP.match(s):
        return "HIMACHAL_PRADESH"
    if s.lower() == "haryana":
        return "HARYANA"
    if s.lower() == "delhi":
        return "Delhi"
    return re.sub(r"\s+", "_", s.upper())


def normalize_district(district: str | None) -> str | None:
    s = (district or "").strip()
    if not s:
        return None
    clean = re.sub(r"\s+district$", "", s, flags=re.IGNORECASE).strip()
    low = clean.lower()
    if low in ("gurugram", "gurgaon"):
        return "GURUGRAM"
    if low in _DISTRICTS:
        return _DISTRICTS[low]
    if re.match(r"^lahul(\s+and\s+)?spiti$", clean, re.IGNORECASE):
        return "Lahul And Spiti"
    return clean


def _has_origin(f: FacilitySearch) -> bool:
    return (
        isinstance(f.origin_latitude, int | float)
        and math.isfinite(f.origin_latitude)
        and isinstance(f.origin_longitude, int | float)
        and math.isfinite(f.origin_longitude)
    )


def _js_limit(limit: float | None, default: int) -> int:
    """Math.min(Math.max(limit || default, 1), 50) — NaN and 0 fall back to the default."""
    n = default if (limit is None or (isinstance(limit, float) and math.isnan(limit)) or limit == 0) else limit
    return int(min(max(n, 1), 50))


def build_query(tenant_id: str, f: FacilitySearch) -> Select[Any]:
    state, district = normalize_state(f.state), normalize_district(f.district)
    q = select(Facility).where(Facility.tenant_id == uuid.UUID(tenant_id), Facility.active.is_(True))
    if state:
        q = q.where(func.lower(Facility.state) == func.lower(state))
    if district:
        q = q.where(func.lower(Facility.district) == func.lower(district))
    if f.city:
        q = q.where(func.lower(Facility.city) == func.lower(f.city))
    if f.pmjay is not None:
        q = q.where(Facility.pmjay_status == f.pmjay)
    if f.hospital_type and f.hospital_type.upper() == "PUBLIC":
        q = q.where(text(GOVERNMENT_SQL))
    elif f.hospital_type:
        q = q.where(func.lower(Facility.hospital_type).like(func.lower(f"%{f.hospital_type}%")))
    if f.locality:
        pat = f"%{f.locality}%"
        q = q.where(
            or_(func.lower(Facility.locality).like(func.lower(pat)), func.lower(Facility.address).like(func.lower(pat)))
        )
    if f.query:
        q = q.where(func.lower(Facility.name).like(func.lower(f"%{f.query}%")))
    if f.facility_id:
        q = q.where(Facility.facility_id == f.facility_id)
    if f.speciality:
        # jsonb @> '["X"]' on either column (JSONB.contains binds the list once, as JSON)
        q = q.where(
            or_(
                Facility.speciality_codes.contains([f.speciality]), Facility.supported_services.contains([f.speciality])
            )
        )
    if f.scheme:
        q = q.join(
            FacilityScheme,
            and_(
                FacilityScheme.facility_id == Facility.id,
                FacilityScheme.tenant_id == Facility.tenant_id,
                FacilityScheme.active.is_(True),
                FacilityScheme.scheme == f.scheme,
            ),
        )
    if f.iphs_level or f.iphs_levels or f.referral_level or f.referral_levels:
        o = FacilityIphsOverlay.__table__.alias("iphs_filter")
        q = q.join(o, and_(o.c.facilityId == Facility.id, o.c.tenantId == Facility.tenant_id, o.c.active.is_(True)))
        if f.iphs_level:
            q = q.where(o.c.iphsLevel == f.iphs_level)
        if f.iphs_levels:
            q = q.where(o.c.iphsLevel.in_(f.iphs_levels))
        if f.referral_level:
            q = q.where(o.c.referralLevel == f.referral_level)
        if f.referral_levels:
            q = q.where(o.c.referralLevel.in_(f.referral_levels))
    if f.service_iphs_levels:
        s = FacilityIphsOverlay.__table__.alias("iphs_service_level")
        q = (
            q.outerjoin(
                s, and_(s.c.facilityId == Facility.id, s.c.tenantId == Facility.tenant_id, s.c.active.is_(True))
            )
            .where(s.c.iphsLevel.in_(f.service_iphs_levels))
            .distinct()
        )
    return q


async def search(db: AsyncSession, tenant_id: str, f: FacilitySearch) -> list[Facility]:
    requested = _js_limit(f.limit, 10)
    candidate_limit = 50 if (f.emergency or _has_origin(f) or f.travel_time_minutes_by_facility_id) else requested
    rank = case((literal_column(GOVERNMENT_SQL), 0), else_=1).label("government_rank")
    q = build_query(tenant_id, f).add_columns(rank).order_by(rank.asc(), Facility.name.asc()).limit(candidate_limit)
    return [row[0] for row in (await db.execute(q)).all()]


def distance_km(facility: Facility, f: FacilitySearch) -> float | None:
    if not _has_origin(f) or facility.latitude is None or facility.longitude is None:
        return None
    lat, lon = float(facility.latitude), float(facility.longitude)
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    return km_between(lat, lon, float(f.origin_latitude or 0), float(f.origin_longitude or 0))


def km_between(lat: float, lon: float, olat: float, olon: float) -> float:
    """Straight-line distance on the earth (haversine), in km to one decimal."""
    rad = math.pi / 180
    a = (
        math.sin((lat - olat) * rad / 2) ** 2
        + math.cos(olat * rad) * math.cos(lat * rad) * math.sin((lon - olon) * rad / 2) ** 2
    )
    km = 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return math.floor(km * 10 + 0.5) / 10  # Math.round


async def search_with_schemes(db: AsyncSession, tenant_id: str, f: FacilitySearch) -> list[dict[str, Any]]:
    facilities = await search(db, tenant_id, f)
    if not facilities:
        return []
    ids = [x.id for x in facilities]
    tid = uuid.UUID(tenant_id)
    schemes: dict[uuid.UUID, list[str]] = {}
    for a in (
        await db.execute(
            select(FacilityScheme)
            .where(
                FacilityScheme.tenant_id == tid, FacilityScheme.facility_id.in_(ids), FacilityScheme.active.is_(True)
            )
            .order_by(FacilityScheme.scheme.asc())
        )
    ).scalars():
        schemes.setdefault(a.facility_id, []).append(a.scheme)
    overlays = {
        o.facility_id: o
        for o in (
            await db.execute(
                select(FacilityIphsOverlay).where(
                    FacilityIphsOverlay.tenant_id == tid,
                    FacilityIphsOverlay.facility_id.in_(ids),
                    FacilityIphsOverlay.active.is_(True),
                )
            )
        ).scalars()
    }
    return assemble(facilities, schemes, overlays, f)


def assemble(
    facilities: list[Facility],
    schemes: dict[Any, list[str]],
    overlays: dict[Any, FacilityIphsOverlay],
    f: FacilitySearch,
    demo: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The in-memory half of searchWithSchemes: attach schemes/overlays/demo capabilities, then rank."""
    from app.modules.facilities import capabilities

    if demo is None:
        demo = capabilities.for_state(f.state or "HARYANA") if f.service_iphs_levels and capabilities.enabled() else []
    demo_by: dict[str, list[dict[str, Any]]] = {}
    for c in demo:
        demo_by.setdefault(c["facilityId"], []).append(c)
    results = []
    for x in facilities:
        travel = None
        if f.travel_time_minutes_by_facility_id:
            travel = f.travel_time_minutes_by_facility_id.get(
                x.facility_id, f.travel_time_minutes_by_facility_id.get(str(x.id))
            )
        results.append(
            {
                "facility": x,
                "schemes": schemes.get(x.id, []),
                "iphsOverlay": overlays.get(x.id),
                "demoCapabilities": demo_by.get(x.facility_id) or demo_by.get(str(x.id)) or [],
                "distanceKm": distance_km(x, f),
                "travelTimeMinutes": travel
                if isinstance(travel, int | float) and math.isfinite(travel) and travel >= 0
                else None,
            }
        )

    def capability_rank(r: dict[str, Any]) -> int:
        cap = r["iphsOverlay"].emergency_capability if r["iphsOverlay"] else None
        if cap == "SOURCE_REPORTED_CAPABLE" or r["facility"].emergency_available is True:
            return 0
        if cap == "SOURCE_REPORTED_NOT_CAPABLE" or r["facility"].emergency_available is False:
            return 2
        return 1

    def key(r: dict[str, Any]) -> tuple[Any, ...]:
        inf = math.inf
        return (
            capability_rank(r) if f.emergency else 0,
            0 if is_government(r["facility"].hospital_type) else 1,
            r["travelTimeMinutes"] if r["travelTimeMinutes"] is not None else inf,
            r["distanceKm"] if r["distanceKm"] is not None else inf,
            locale_key(r["facility"].name),
        )

    results.sort(key=key)
    return results[: _js_limit(f.limit, 10)]
