"""src/facilities/facility-admin.controller.ts and patient-facility.controller.ts"""

from __future__ import annotations

import math
import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.body import read_body
from app.core.config import js_number
from app.core.db import get_db, row_json
from app.core.errors import bad_request, unauthorized
from app.core.jsjson import JSONResponseJS
from app.core.jstext import locale_key
from app.core.security.guards import require_worker_role
from app.core.security.identity import HostIdentity, require_identity
from app.modules.auth.models import MobileUser
from app.modules.facilities import directory, importer
from app.modules.facilities.search import FacilitySearch, km_between, search, search_with_schemes

router = APIRouter()


async def _worker(request: Request) -> HostIdentity:
    identity = await require_identity(request)
    require_worker_role(identity)
    return identity


@router.post("/admin/facilities/import/structured", status_code=201)
async def import_structured(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    return JSONResponseJS(await importer.import_structured(db, identity.tenant_id, await read_body(request)), 201)


@router.post("/admin/facilities/import/documents/{document_id}", status_code=201)
async def import_document(document_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    return JSONResponseJS(
        await importer.import_document(db, identity.tenant_id, document_id, await read_body(request)), 201
    )


@router.post("/admin/facilities/import/documents/{document_id}/file", status_code=201)
async def import_file(document_id: str, request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    form = await request.form() if (request.headers.get("content-type") or "").startswith("multipart/") else None
    upload = form.get("file") if form else None
    data = await upload.read() if isinstance(upload, UploadFile) else b""
    if not data or not isinstance(upload, UploadFile):
        raise bad_request("file is required.")
    meta = {k: v for k, v in form.items() if isinstance(v, str)} if form else {}
    return JSONResponseJS(
        await importer.import_file(
            db, identity.tenant_id, document_id, data, upload.filename or "upload", upload.content_type, meta
        ),
        201,
    )


def _num(value: str | None) -> float | None:
    """query.x ? Number(query.x) : undefined"""
    return js_number(value) if value else None


@router.get("/admin/facilities")
async def admin_list(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await _worker(request)
    q = request.query_params
    f = FacilitySearch(
        state=q.get("state"),
        district=q.get("district"),
        locality=q.get("locality"),
        hospital_type=q.get("hospitalType"),
        query=q.get("query"),
        pmjay=None if q.get("pmjay") is None else q.get("pmjay") == "true",
        scheme=q.get("scheme"),
        speciality=q.get("speciality"),
        facility_id=q.get("facilityId"),
        iphs_level=q.get("iphsLevel"),
        referral_level=q.get("referralLevel"),
        emergency=q.get("emergency") == "true",
        origin_latitude=_num(q.get("latitude")),
        origin_longitude=_num(q.get("longitude")),
        limit=_num(q.get("limit")),
    )
    return JSONResponseJS([row_json(x) for x in await search(db, identity.tenant_id, f)])


def patient_origin(params: Any) -> tuple[float, float] | None:
    """The patient's position for "nearest first", if the app sent both latitude and longitude. Rounded to 3 decimals
    (about 100 m): enough to pick the nearest facility, and no exact home position is kept or used."""
    raw = [str(params.get(k) or "").strip() for k in ("latitude", "longitude")]
    if not all(raw):
        return None  # js_number would read a missing value as 0
    lat, lon = js_number(raw[0]), js_number(raw[1])
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return round(lat, 3), round(lon, 3)


FAR_AWAY_KM = 50.0  # a position farther than this from every facility is not used (travelling, or a demo elsewhere)


def in_reach(rows: list[dict[str, Any]]) -> bool:
    """Some facility with a distance is within FAR_AWAY_KM: only then is "nearest first" useful."""
    return any(f["distanceKm"] is not None and f["distanceKm"] <= FAR_AWAY_KM for f in rows)


def stored_distance(entry: dict[str, Any], origin: tuple[float, float] | None) -> float | None:
    """Distance to a directory facility from its stored coordinates; None when either point is missing."""
    lat, lon = entry.get("latitude"), entry.get("longitude")
    if origin is None or lat is None or lon is None:
        return None
    return km_between(lat, lon, *origin)


def nearest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Facilities with a distance first, nearest first; then the rest by name."""
    return sorted(
        rows,
        key=lambda f: (f["distanceKm"] is None, f["distanceKm"] or 0.0, locale_key(str(f["name"]))),
    )


def _pmjay(schemes: list[str]) -> bool:
    return any(re.sub(r"[\s_-]+", "", s.upper()) in ("PMJAY", "AYUSHMANBHARAT") for s in schemes)


@router.get("/patient/facilities")
async def patient_list(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    if identity.auth_type != "MOBILE" or not identity.mobile_user_id:
        raise unauthorized("Mobile authentication is required.")
    patient = (
        await db.execute(
            select(MobileUser).where(
                MobileUser.id == uuid.UUID(identity.mobile_user_id),
                MobileUser.tenant_id == uuid.UUID(identity.tenant_id),
                MobileUser.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if patient is None:
        raise unauthorized("Mobile patient is unavailable.")
    raw_limit = js_number(request.query_params.get("limit"))
    limit = int(min(max(20 if (math.isnan(raw_limit) or raw_limit == 0) else raw_limit, 1), 50))
    query = (request.query_params.get("query") or "").strip() or None
    origin = patient_origin(request.query_params)
    search_from = FacilitySearch(
        state=patient.state,
        district=patient.district,
        query=query,
        limit=50,
        origin_latitude=origin[0] if origin else None,
        origin_longitude=origin[1] if origin else None,
    )
    results = await search_with_schemes(db, identity.tenant_id, search_from)
    src = directory.source()
    listed = directory.find(state=patient.state, district=patient.district, limit=50)
    stored = {d["facilityId"]: d for d in listed}  # stored coordinates, for a database row that has none
    facilities: dict[str, dict[str, Any]] = {}
    for r in results:
        x, overlay = r["facility"], r["iphsOverlay"]
        same = stored.get(x.facility_id, {})
        own_point = x.latitude is not None and x.longitude is not None
        facilities[x.facility_id] = {
            "id": x.facility_id,
            "name": x.name,
            "facilityType": x.hospital_type or None,
            "ownership": None,
            "address": x.address or None,
            "city": x.city or x.locality or None,
            "district": x.district or None,
            "state": x.state or None,
            "contactNumber": x.contact_number or None,
            "schemes": r["schemes"],
            "pmjayListed": x.pmjay_status is True or _pmjay(r["schemes"]),
            "iphsLevel": overlay.iphs_level if overlay and overlay.iphs_level else "UNKNOWN",
            "emergencyCapability": (
                overlay.emergency_capability
                if overlay and overlay.emergency_capability
                else "SOURCE_REPORTED_CAPABLE"
                if x.emergency_available is True
                else "SOURCE_REPORTED_NOT_CAPABLE"
                if x.emergency_available is False
                else "UNKNOWN"
            ),
            "distanceKm": r["distanceKm"] if own_point else stored_distance(same, origin),
            "latitude": float(x.latitude) if own_point else same.get("latitude"),
            "longitude": float(x.longitude) if own_point else same.get("longitude"),
            "locationAccuracy": None if own_point else same.get("locationAccuracy"),
            "travelTimeMinutes": r["travelTimeMinutes"],
            "sourceKind": "STRUCTURED_FACILITY_DATABASE",
            "sourceVersion": x.source_version or None,
        }
    for d in listed:
        if d["facilityId"] in facilities:
            continue
        facilities[d["facilityId"]] = {
            "id": d["facilityId"],
            "name": d["name"],
            "facilityType": d["facilityType"],
            "ownership": d["ownership"],
            "address": d["address"],
            "city": d["city"],
            "district": d["district"],
            "state": d["state"],
            "contactNumber": d["contact"],
            "schemes": [d["scheme"]] if d["scheme"] else [],
            "pmjayListed": re.sub(r"[\s-]+", "", (d["scheme"] or "").upper()) == "PMJAY",
            "iphsLevel": d["iphsLevel"],
            "emergencyCapability": "UNKNOWN",
            "distanceKm": stored_distance(d, origin),
            "latitude": d["latitude"],
            "longitude": d["longitude"],
            "locationAccuracy": d["locationAccuracy"],
            "travelTimeMinutes": None,
            "sourceKind": "NHA_FACILITY_DIRECTORY",
            "sourceVersion": src["version"] if src else None,
        }
    if origin and not in_reach(list(facilities.values())):
        for f in facilities.values():  # far from the district: the list stays by area, with no distances
            f["distanceKm"] = None
        origin = None
    if origin:
        return JSONResponseJS(
            {
                "scope": {"state": patient.state, "district": patient.district, "matchType": "NEAREST"},
                "facilities": nearest_first(list(facilities.values()))[:limit],
                "notice": "Nearest first, by straight-line distance from your location. A distance to a facility "
                "marked AREA is approximate. Current services and availability must be confirmed with the facility.",
            }
        )
    ordered = sorted(facilities.values(), key=lambda f: locale_key(str(f["name"])))
    return JSONResponseJS(
        {
            "scope": {"state": patient.state, "district": patient.district, "matchType": "AREA"},
            "facilities": ordered[:limit],
            "notice": "Facilities are matched to your registered area. Current services and availability must be "
            "confirmed with the facility.",
        }
    )
