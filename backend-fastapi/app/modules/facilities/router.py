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
from app.modules.facilities.search import FacilitySearch, search, search_with_schemes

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
    results = await search_with_schemes(
        db, identity.tenant_id, FacilitySearch(state=patient.state, district=patient.district, query=query, limit=50)
    )
    src = directory.source()
    listed = directory.find(state=patient.state, district=patient.district, limit=50)
    facilities: dict[str, dict[str, Any]] = {}
    for r in results:
        x, overlay = r["facility"], r["iphsOverlay"]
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
            "distanceKm": r["distanceKm"],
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
            "distanceKm": None,
            "travelTimeMinutes": None,
            "sourceKind": "NHA_FACILITY_DIRECTORY",
            "sourceVersion": src["version"] if src else None,
        }
    ordered = sorted(facilities.values(), key=lambda f: locale_key(str(f["name"])))
    return JSONResponseJS(
        {
            "scope": {"state": patient.state, "district": patient.district, "matchType": "AREA"},
            "facilities": ordered[:limit],
            "notice": "Facilities are matched to your registered area. Current services and availability must be "
            "confirmed with the facility.",
        }
    )
