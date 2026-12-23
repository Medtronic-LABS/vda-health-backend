"""Facility imports, ported from src/facilities/facility-import.service.ts.

All three imports write facilities and refresh the IPHS overlay (Haryana and Himachal Pradesh only).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import bad_request, not_found
from app.core.jstext import collapse_ws, js_trim
from app.modules.facilities.iphs import IPHS_SOURCE, classify, supports_overlay
from app.modules.facilities.models import Facility, FacilityIphsOverlay, FacilityScheme
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.parser import parse_document

A = re.ASCII


def _s(value: Any) -> str | None:
    """value?.trim() for strings; anything else is treated as absent."""
    return js_trim(value) if isinstance(value, str) else None


async def _find_facility(db: AsyncSession, tenant_id: uuid.UUID, facility_id: str) -> Facility | None:
    return (
        await db.execute(select(Facility).where(Facility.tenant_id == tenant_id, Facility.facility_id == facility_id))
    ).scalar_one_or_none()


async def upsert_overlay(db: AsyncSession, facility: Facility) -> None:
    if not supports_overlay(facility.state):
        return
    state = re.sub(r"\s+", "_", (facility.state or "").strip().upper())
    c = classify(facility.hospital_type, facility.emergency_available)
    overlay = (
        await db.execute(
            select(FacilityIphsOverlay).where(
                FacilityIphsOverlay.tenant_id == facility.tenant_id,
                FacilityIphsOverlay.facility_id == facility.id,
                FacilityIphsOverlay.state == state,
            )
        )
    ).scalar_one_or_none()
    if overlay is None:
        overlay = FacilityIphsOverlay(
            tenant_id=facility.tenant_id,
            facility_id=facility.id,
            state=state,
            iphs_services={"status": "NOT_VERIFIED", "services": []},
            iphs_verified=False,
        )
        db.add(overlay)
    overlay.iphs_level = c["iphsLevel"]
    overlay.iphs_classification = c["iphsClassification"]
    overlay.referral_level = c["referralLevel"]
    overlay.emergency_capability = c["emergencyCapability"]
    overlay.classification_basis = c["classificationBasis"]
    overlay.iphs_source = IPHS_SOURCE
    overlay.active = True
    await db.commit()


async def import_structured(db: AsyncSession, tenant_id: str, data: Any) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    state, scheme, source = _s(data.get("state")), _s(data.get("scheme")), _s(data.get("source"))
    if not state or not scheme or not source:
        raise bad_request("state, scheme and source are required.")
    tid = uuid.UUID(tenant_id)
    inserted = updated = created = skipped = 0
    seen: set[str] = set()
    for raw in data.get("rows") or []:
        raw = raw if isinstance(raw, dict) else {}
        code = _s(raw.get("hospitalCode"))
        name = js_trim(collapse_ws(raw["hospitalName"])) if isinstance(raw.get("hospitalName"), str) else None
        district = js_trim(collapse_ws(raw["district"])) if isinstance(raw.get("district"), str) else None
        if not code or not re.match(r"^(?:HOSP\d|HS\d)", code, A) or not name or not district:
            skipped += 1
            continue
        if code in seen:
            skipped += 1
            continue
        seen.add(code)
        facility = await _find_facility(db, tid, code)
        if facility and ((facility.state and facility.state != state) or facility.name != name):
            raise bad_request(f"FACILITY_CODE_CONFLICT:{code}")
        is_new = facility is None
        if facility is None:
            facility = Facility(tenant_id=tid, facility_id=code, name=name)
            db.add(facility)
        facility.name = name
        facility.state = state
        facility.district = district
        facility.hospital_type = _s(raw.get("hospitalType")) or None
        codes: list[str] = []
        for x in raw.get("specialityCodes") or []:
            t = js_trim(x) if isinstance(x, str) else x
            if t and t not in codes:
                codes.append(t)
        facility.speciality_codes = codes
        facility.source_document_id = None
        facility.source_version = data.get("sourceVersion") or None
        facility.source_url = data.get("sourceUrl") or None
        facility.source_updated_at = (
            datetime.fromisoformat(str(data["sourceUpdatedAt"]).replace("Z", "+00:00"))
            if data.get("sourceUpdatedAt")
            else None
        )
        facility.active = True
        await db.commit()
        await upsert_overlay(db, facility)
        if is_new:
            inserted += 1
        else:
            updated += 1
        exists = (
            await db.execute(
                select(FacilityScheme.id).where(
                    FacilityScheme.tenant_id == tid,
                    FacilityScheme.facility_id == facility.id,
                    FacilityScheme.scheme == scheme,
                )
            )
        ).first()
        if not exists:
            db.add(
                FacilityScheme(
                    tenant_id=tid,
                    facility_id=facility.id,
                    scheme=scheme,
                    status="SOURCE_LISTED",
                    source=source,
                    source_url=data.get("sourceUrl") or None,
                    active=True,
                )
            )
            await db.commit()
            created += 1
    return {
        "inserted": inserted,
        "updated": updated,
        "associationsCreated": created,
        "skipped": skipped,
        "uniqueSourceCodes": len(seen),
    }


def _explicit_row(entry: str) -> dict[str, Any] | None:
    m = re.match(r"^(HOSP\d[A-Z0-9]+)", entry, A)
    phone = re.search(r"\b(\d{10})\b", entry, A)
    if not m or not phone or not phone.start():
        return None
    cols = [js_trim(collapse_ws(v)) for v in re.split(r"\t+|\s{2,}", js_trim(entry[len(m.group(1)) : phone.start()]))]
    cols = [c for c in cols if c]
    return {"facilityId": m.group(1), "name": cols[0], "district": " ".join(cols[1:])} if len(cols) >= 2 else None


def extract_table_rows(text: str) -> list[dict[str, Any]]:
    if not re.search(r"hospital\s+id", text, re.I) or not re.search(r"hospital\s+name", text, re.I):
        return []
    entries = re.split(r"(?=HOSP\d)", text, flags=A)[1:]
    candidates = [r for r in (_explicit_row(e) for e in entries) if r]
    districts = sorted({r["district"] for r in candidates if r["district"]}, key=len, reverse=True)
    rows: list[dict[str, Any]] = []
    for entry in entries:
        m = re.match(r"^(HOSP\d[A-Z0-9]+)", entry, A)
        phone = re.search(r"\b(\d{10})\b", entry, A)
        if not m or not phone or not phone.start():
            continue
        fid = m.group(1)
        tail = js_trim(collapse_ws(entry[phone.end() :]))
        typ = re.match(r"^(GOI|Public|Private\s*\([^)]*\))(.*)$", tail, re.I | re.S)
        before = js_trim(entry[len(fid) : phone.start()])
        cols = [c for c in (js_trim(collapse_ws(v)) for v in re.split(r"\t+|\s{2,}", before)) if c]
        norm_before = js_trim(collapse_ws(before))
        recovered = (
            next((d for d in districts if norm_before.lower().endswith(d.lower())), None) if len(cols) < 2 else None
        )
        if not typ or (len(cols) < 2 and not recovered):
            continue
        name = cols[0] if len(cols) >= 2 else js_trim(norm_before[: -len(recovered or "")])
        district = " ".join(cols[1:]) if len(cols) >= 2 else recovered
        empanelment = js_trim(typ.group(2)) or None
        rows.append(
            {
                "facilityId": fid,
                "name": name,
                "district": district,
                "contactNumber": phone.group(1),
                "hospitalType": collapse_ws(typ.group(1)),
                "empanelmentType": empanelment,
                "pmjayStatus": re.search(r"pm\s*-?\s*jay", empanelment or "", re.I) is not None,
            }
        )
    return rows


async def _document(db: AsyncSession, tenant_id: str, document_id: str) -> KnowledgeDocument:
    doc = (
        await db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == uuid.UUID(document_id), KnowledgeDocument.tenant_id == uuid.UUID(tenant_id)
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise not_found("FACILITY_SOURCE_DOCUMENT_NOT_FOUND")
    if doc.status != "ACTIVE":
        raise bad_request("FACILITY_SOURCE_DOCUMENT_MUST_BE_ACTIVE")
    return doc


_ROW_ATTRS = {
    "facilityId": "facility_id",
    "name": "name",
    "district": "district",
    "contactNumber": "contact_number",
    "hospitalType": "hospital_type",
    "empanelmentType": "empanelment_type",
    "pmjayStatus": "pmjay_status",
}


async def _save_rows(
    db: AsyncSession, tenant_id: str, document_id: str, rows: list[dict[str, Any]], meta: dict[str, Any]
) -> dict[str, Any]:
    state = _s(meta.get("state"))
    if not state:
        raise bad_request("state is required; it must be supplied from the authoritative source.")
    if not rows:
        raise bad_request("No unambiguous facility rows found. Upload a structured CSV or JSON dataset instead.")
    tid, did = uuid.UUID(tenant_id), uuid.UUID(document_id)
    for row in rows:
        facility = await _find_facility(db, tid, row["facilityId"])
        if facility is None:
            facility = Facility(tenant_id=tid, facility_id=row["facilityId"], name=row["name"], source_document_id=did)
            db.add(facility)
        for key, attr in _ROW_ATTRS.items():
            if key in row:
                setattr(facility, attr, row[key])
        facility.state = state
        facility.source_document_id = did
        facility.source_version = meta.get("sourceVersion") or None
        facility.source_url = meta.get("sourceUrl") or None
        facility.active = True
        await db.commit()
        await upsert_overlay(db, facility)
    return {"sourceDocumentId": document_id, "imported": len(rows), "state": state}


async def import_document(db: AsyncSession, tenant_id: str, document_id: str, meta: Any) -> dict[str, Any]:
    meta = meta if isinstance(meta, dict) else {}
    if not _s(meta.get("state")):
        raise bad_request("state is required; it must be supplied from the authoritative source.")
    await _document(db, tenant_id, document_id)
    chunks = (
        (
            await db.execute(
                select(KnowledgeChunk.content)
                .where(
                    KnowledgeChunk.document_id == uuid.UUID(document_id),
                    KnowledgeChunk.tenant_id == uuid.UUID(tenant_id),
                )
                .order_by(KnowledgeChunk.chunk_index.asc())
            )
        )
        .scalars()
        .all()
    )
    return await _save_rows(db, tenant_id, document_id, extract_table_rows("\n".join(chunks)), meta)


async def import_file(
    db: AsyncSession, tenant_id: str, document_id: str, data: bytes, filename: str, mime_type: str | None, meta: Any
) -> dict[str, Any]:
    meta = meta if isinstance(meta, dict) else {}
    doc = await _document(db, tenant_id, document_id)
    parsed = parse_document(data, filename, mime_type)
    if doc.checksum and doc.checksum != parsed["checksum"]:
        raise bad_request("FACILITY_SOURCE_CHECKSUM_MISMATCH")
    return await _save_rows(db, tenant_id, document_id, extract_table_rows(parsed["content"]), meta)
