"""Prescriptions: upload + extraction, patient views, the worker verification worklist and decisions.
Ported from src/prescriptions/prescription.service.ts.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.core.db import sessionmaker
from app.core.errors import HttpError, bad_request, conflict, not_found, service_unavailable
from app.core.jsjson import js_iso, js_parse_date, to_local_naive
from app.core.jstext import js_str, js_strict_equal, js_trim
from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateOptions, ai_provider
from app.modules.audit.service import log_event
from app.modules.auth.models import MobileUser
from app.modules.knowledge.parser import parse_document
from app.modules.notifications.service import PushStore, push_notifications
from app.modules.patients.models import SyntheticPatient
from app.modules.prescriptions.models import Prescription

logger = logging.getLogger("PrescriptionService")

MULTIMODAL = ("application/pdf", "image/jpeg", "image/png", "image/webp")
ACCEPTED = (*MULTIMODAL, "text/plain", "text/markdown")
DECIDED = ("VERIFIED", "REJECTED", "NEEDS_RESUBMISSION", "SUPERSEDED")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

EXTRACTION_PROMPT = (
    "You are extracting information from a patient's prescription image or PDF.\n\n"
    "DOCUMENT EXTRACTION ONLY. Read only facts actually visible in the document; do not provide medical explanation "
    "or advice. Do not guess handwriting. If a medicine name, dosage, frequency, timing, duration, diagnosis, test, "
    "doctor name, or date is unclear, return null and use LOW confidence. Return only the requested JSON structure."
)


def extraction_schema() -> dict[str, Any]:
    nullable = {"type": "STRING", "nullable": True}
    confidence = {"type": "STRING", "enum": ["HIGH", "MEDIUM", "LOW"]}
    return {
        "type": "OBJECT",
        "properties": {
            "prescriptionDate": nullable,
            "doctorName": nullable,
            "facilityName": nullable,
            "diagnosis": nullable,
            "medicines": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "rawName": nullable,
                        "normalizedName": nullable,
                        "strength": nullable,
                        "dosage": nullable,
                        "dosageForm": nullable,
                        "route": nullable,
                        "frequency": nullable,
                        "timing": nullable,
                        "duration": nullable,
                        "instructions": nullable,
                        "confidence": confidence,
                    },
                },
            },
            "investigations": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "rawName": nullable,
                        "normalizedName": nullable,
                        "reason": nullable,
                        "instructions": nullable,
                        "confidence": confidence,
                    },
                },
            },
            "instructions": {"type": "ARRAY", "items": nullable},
            "followUp": nullable,
        },
        "required": ["medicines", "investigations"],
    }


def _or_none(v: Any) -> Any:
    """`value || null`"""
    return v if v not in (None, "", 0, False) else None


# ---- text extraction (text/plain, text/markdown) ---------------------------------------------------------

_MED_LINE = re.compile(r"^([A-Za-z][A-Za-z .-]{1,80}?)\s+(\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml))\b(.*)$", re.I | re.A)
_FINDS = {
    "dosage": re.compile(r"\b\d+\s*(?:tablet|tab|capsule|cap|ml)\b", re.I | re.A),
    "frequency": re.compile(r"\b(?:once|twice|three times)\s+(?:a\s+)?daily\b|\b(?:OD|BD|TDS)\b", re.I | re.A),
    "route": re.compile(r"\b(?:oral|topical|inhaled|injection)\b", re.I | re.A),
    "timing": re.compile(r"\b(?:morning|afternoon|night|before meals|after meals|with meals)\b", re.I | re.A),
    "duration": re.compile(r"\b(?:for\s+)?\d+\s+days?\b", re.I | re.A),
}
_KNOWN_TESTS = re.compile(r"\b(HbA1c|CBC|Lipid Profile|Creatinine|Blood Sugar|Fasting Blood Sugar|PPBS)\b", re.I | re.A)


def extract_medications(text: str) -> list[dict[str, Any]]:
    out = []
    for line in re.split(r"\r?\n", text):
        m = _MED_LINE.match(js_trim(line))
        if not m:
            continue
        rest = js_trim(m.group(3))

        def find(key: str, rest: str = rest) -> str | None:
            hit = _FINDS[key].search(rest)
            return hit.group(0) if hit else None

        out.append(
            {
                "medicationName": js_trim(m.group(1)),
                "strength": js_trim(m.group(2)),
                "dosage": find("dosage"),
                "frequency": find("frequency"),
                "route": find("route"),
                "timing": find("timing"),
                "duration": find("duration"),
                "instructions": rest or None,
            }
        )
    return out


def extract_investigations(text: str) -> list[dict[str, Any]]:
    found: dict[str, str] = {}
    for m in _KNOWN_TESTS.finditer(text):
        raw = js_trim(m.group(0))
        found[raw.lower()] = raw
    return [
        {"rawName": raw, "normalizedName": raw, "reason": None, "instructions": None, "confidence": "HIGH"}
        for raw in found.values()
    ]


async def extract_with_gemini(data: bytes, mime_type: str | None) -> dict[str, Any]:
    provider = ai_provider()
    try:
        if (await provider.health_check()).status != "AVAILABLE":
            raise service_unavailable("PRESCRIPTION_SERVICE_UNAVAILABLE")
        result = await provider.generate(
            EXTRACTION_PROMPT,
            GenerateOptions(
                response_format="json",
                temperature=0,
                timeout_ms=120000,
                telemetry_label="MULTIMODAL_PRESCRIPTION",
                inline_data=[(mime_type or "application/octet-stream", data)],
                json_schema=extraction_schema(),
            ),
        )
        j = result.json
        if not (j and isinstance(j.get("medicines"), list) and isinstance(j.get("investigations"), list)):
            raise ValueError("INVALID_PRESCRIPTION_EXTRACTION")

        def med(m: Any) -> dict[str, Any]:
            if not isinstance(m, dict):
                raise TypeError("Cannot read properties of medicine")
            out = {
                k: _or_none(m.get(src))
                for k, src in (
                    ("medicationName", "rawName"),
                    ("normalizedName", "normalizedName"),
                    ("strength", "strength"),
                    ("dosage", "dosage"),
                    ("dosageForm", "dosageForm"),
                    ("route", "route"),
                    ("frequency", "frequency"),
                    ("timing", "timing"),
                    ("duration", "duration"),
                    ("instructions", "instructions"),
                )
            }
            out["confidence"] = _or_none(m.get("confidence")) or "LOW"
            return out

        def inv(i: Any) -> dict[str, Any]:
            if not isinstance(i, dict):
                raise TypeError("Cannot read properties of investigation")
            out = {k: _or_none(i.get(k)) for k in ("rawName", "normalizedName", "reason", "instructions")}
            out["confidence"] = _or_none(i.get("confidence")) or "LOW"
            return out

        return {
            "prescriptionDate": _or_none(j.get("prescriptionDate")),
            "doctorName": _or_none(j.get("doctorName")),
            "medicines": [med(m) for m in j["medicines"]],
            "investigations": [inv(i) for i in j["investigations"]],
        }
    except HttpError as err:
        if err.status == 503:
            raise
        raise bad_request("PRESCRIPTION_EXTRACTION_FAILED") from None
    except Exception as err:  # the old catch-all: provider failures are 503, anything else 400
        message = str(err)
        if re.search(
            r"GEMINI_PROVIDER_UNAVAILABLE|Gemini API returned status (401|403|408|429|500|502|503|504)|abort|timeout",
            message,
            re.I,
        ):
            raise service_unavailable("PRESCRIPTION_SERVICE_UNAVAILABLE") from None
        raise bad_request("PRESCRIPTION_EXTRACTION_FAILED") from None


def _parse_date(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = js_parse_date(js_str(value))
    return to_local_naive(parsed) if parsed else None


def _extraction_status(medications: list[dict[str, Any]]) -> str:
    def ok(m: dict[str, Any]) -> bool:
        name = m.get("medicationName") or m.get("normalizedName")
        conf = m.get("confidence") or "HIGH"
        return bool(name and js_trim(name)) and js_str(conf).upper() != "LOW"

    return "EXTRACTED" if medications and all(ok(m) for m in medications) else "REVIEW_REQUIRED"


async def upload(
    db: AsyncSession, tenant_id: str, patient_ref: str, session_id: str | None, data: bytes, filename: str, mime: str
) -> dict[str, Any]:
    if not data:
        raise bad_request("INVALID_FILE")
    mime_type = mime or ""
    if mime_type not in ACCEPTED:
        raise bad_request("UNSUPPORTED_FILE")
    multimodal = mime_type in MULTIMODAL
    if multimodal:
        parsed = {"content": "", "checksum": hashlib.sha256(data).hexdigest()}
    else:
        parsed = parse_document(data, filename, mime)
    extracted = await extract_with_gemini(data, mime) if multimodal else None
    medications = extracted["medicines"] if extracted is not None else extract_medications(parsed["content"])
    investigations = extracted["investigations"] if extracted is not None else extract_investigations(parsed["content"])
    status = _extraction_status(medications)
    record = Prescription(
        tenant_id=uuid.UUID(tenant_id),
        patient_ref=patient_ref,
        session_id=uuid.UUID(session_id) if session_id else None,
        prescription_id=str(uuid.uuid4()),
        source_document_id=str(uuid.uuid4()),
        filename=filename,
        source_mime_type=mime_type,
        source_file=data,
        checksum=parsed["checksum"],
        extracted_text=parsed["content"],
        medications=medications,
        investigations=investigations,
        extraction_status=status,
        verification_status="PENDING_VERIFICATION" if status == "EXTRACTED" else "UNVERIFIED",
        prescription_date=_parse_date(extracted.get("prescriptionDate") if extracted else None),
        prescriber_name=(extracted.get("doctorName") if extracted else None) or None,
        verified_medications=None,
        verified_investigations=None,
        plan_revision=1,
        active_plan=False,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record, ["id", "created_at", "updated_at", "supersedes_prescription_id"])
    return patient_view(record)


async def _rows(db: AsyncSession, *where: Any, order: tuple[Any, ...] | None = None) -> list[Prescription]:
    q = select(Prescription).where(*where).order_by(*(order or (Prescription.created_at.desc(),)))
    return list((await db.execute(q)).scalars())


async def list_prescriptions(db: AsyncSession, tenant_id: str, patient_ref: str | None = None) -> list[dict[str, Any]]:
    tid = uuid.UUID(tenant_id)
    where = [Prescription.tenant_id == tid] + ([Prescription.patient_ref == patient_ref] if patient_ref else [])
    return [patient_view(r) for r in await _rows(db, *where)]


async def list_for_session(db: AsyncSession, tenant_id: str, patient_ref: str, session_id: str) -> list[dict[str, Any]]:
    rows = await _rows(
        db,
        Prescription.tenant_id == uuid.UUID(tenant_id),
        Prescription.patient_ref == patient_ref,
        Prescription.session_id == uuid.UUID(session_id),
    )
    return [patient_view(r) for r in rows]


async def current_session_state(db: AsyncSession, tenant_id: str, patient_ref: str) -> dict[str, Any]:
    tid = uuid.UUID(tenant_id)
    active = await _rows(
        db,
        Prescription.tenant_id == tid,
        Prescription.patient_ref == patient_ref,
        Prescription.verification_status == "VERIFIED",
        Prescription.active_plan.is_(True),
        order=(Prescription.plan_revision.desc(), Prescription.created_at.desc()),
    )
    latest = await _rows(db, Prescription.tenant_id == tid, Prescription.patient_ref == patient_ref)
    return {
        "activePlan": patient_view(active[0]) if active else None,
        "latestSubmission": patient_status_view(latest[0]) if latest else None,
    }


async def approved_for_patient(db: AsyncSession, tenant_id: str, patient_ref: str) -> list[dict[str, Any]]:
    rows = await _rows(
        db,
        Prescription.tenant_id == uuid.UUID(tenant_id),
        Prescription.patient_ref == patient_ref,
        Prescription.verification_status == "VERIFIED",
        Prescription.active_plan.is_(True),
    )
    return [patient_view(r) for r in rows]


def _str_or_none(v: Any) -> str | None:
    return str(v) if v is not None else None


def patient_view(r: Prescription) -> dict[str, Any]:
    verified = r.verification_status == "VERIFIED"
    return {
        "id": str(r.id),
        "prescriptionId": r.prescription_id,
        "sessionId": _str_or_none(r.session_id),
        "filename": r.filename,
        "medications": (r.verified_medications or []) if verified else [],
        "investigations": (r.verified_investigations or []) if verified else [],
        "extractionStatus": r.extraction_status,
        "verificationStatus": r.verification_status,
        "activePlan": r.active_plan,
        "planRevision": r.plan_revision,
        "supersedesPrescriptionId": _str_or_none(r.supersedes_prescription_id),
        "createdAt": js_iso(r.created_at),
        "updatedAt": js_iso(r.updated_at),
    }


def patient_status_view(r: Prescription) -> dict[str, Any]:
    decision_visible = r.verification_status in ("REJECTED", "NEEDS_RESUBMISSION")
    extraction_visible = r.verification_status in ("PENDING_VERIFICATION", "UNVERIFIED") and r.extraction_status in (
        "EXTRACTED",
        "REVIEW_REQUIRED",
    )

    def field(v: Any) -> str | None:
        return js_trim(v) if isinstance(v, str) and js_trim(v) else None

    out: dict[str, Any] = {
        "id": str(r.id),
        "prescriptionId": r.prescription_id,
        "filename": r.filename,
        "extractionStatus": r.extraction_status,
        "verificationStatus": r.verification_status,
        "activePlan": r.active_plan,
        "planRevision": r.plan_revision,
        "patientReviewReason": r.patient_review_reason if decision_visible else None,
    }
    if extraction_visible:
        meds = []
        for item in r.medications:
            name = field(item.get("medicationName")) or field(item.get("normalizedName"))
            if name:
                meds.append(
                    {
                        "name": name,
                        "strength": field(item.get("strength")),
                        "frequency": field(item.get("frequency")),
                        "timing": field(item.get("timing")),
                        "uncertain": item.get("confidence") == "LOW",
                    }
                )
        invs = []
        for item in r.investigations:
            name = field(item.get("rawName")) or field(item.get("normalizedName"))
            if name:
                invs.append({"name": name, "uncertain": item.get("confidence") == "LOW"})
        out["extractedDetails"] = {"medications": meds, "investigations": invs}
    out["createdAt"] = js_iso(r.created_at)
    out["updatedAt"] = js_iso(r.updated_at)
    return out


# ---- worker views ---------------------------------------------------------------------------------------


def _alnum(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", value)


def prescription_code(rid: Any) -> str:
    return f"RX-{_alnum(str(rid or ''))[:6].upper() or '000000'}"


def normalize_medication_rows(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = js_trim(
            js_str(
                item.get("medicationName")
                or item.get("rawName")
                or item.get("name")
                or item.get("normalizedName")
                or ""
            )
        )
        row = dict(item)
        mn = item.get("medicationName")
        row["medicationName"] = name or (mn if mn is not None else "")
        for key in (
            "normalizedName",
            "strength",
            "dosage",
            "dosageForm",
            "route",
            "frequency",
            "timing",
            "duration",
            "instructions",
        ):
            row[key] = item.get(key)
        out.append(row)
    return out


def normalize_investigation_rows(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        raw = js_trim(js_str(item.get("rawName") or item.get("name") or item.get("normalizedName") or ""))
        row = dict(item)
        rn = item.get("rawName")
        row["rawName"] = raw or (rn if rn is not None else "")
        nn = item.get("normalizedName")
        row["normalizedName"] = nn if nn is not None else (raw or None)
        row["reason"] = item.get("reason")
        row["instructions"] = item.get("instructions")
        out.append(row)
    return out


def effective_medications(r: Prescription) -> list[dict[str, Any]]:
    if isinstance(r.verified_medications, list) and r.verified_medications:
        return normalize_medication_rows(r.verified_medications)
    return normalize_medication_rows(r.medications)


def effective_investigations(r: Prescription) -> list[dict[str, Any]]:
    if isinstance(r.verified_investigations, list) and r.verified_investigations:
        return normalize_investigation_rows(r.verified_investigations)
    return normalize_investigation_rows(r.investigations)


def medication_preview(meds: list[dict[str, Any]]) -> list[str]:
    out = []
    for item in meds:
        name = js_trim(
            js_str(
                item.get("medicationName")
                or item.get("rawName")
                or item.get("name")
                or item.get("normalizedName")
                or ""
            )
        )
        strength = js_trim(js_str(item.get("strength") or ""))
        text = (f"{name} {strength}" if strength and strength.lower() not in name.lower() else name) if name else ""
        if text:
            out.append(text)
    return out[:3]


def _blank_summary(ref: str, ptype: str, code: str, name: str) -> dict[str, Any]:
    return {
        "patientRef": ref,
        "patientType": ptype,
        "patientCode": code,
        "fullName": name,
        "age": None,
        "gender": None,
        "phone": None,
        "district": None,
        "state": None,
        "preferredLanguage": None,
        "abhaNumber": None,
    }


def fallback_patient_summary(patient_ref: str) -> dict[str, Any]:
    ref = str(patient_ref or "unknown")
    if ref.startswith("mobile-user:"):
        pid = ref[len("mobile-user:") :]
        return _blank_summary(
            ref, "MOBILE_USER", f"PT-{_alnum(pid)[:6].upper() or 'MOBILE'}", f"Mobile Patient ({pid[:8]})"
        )
    if ref.startswith("synthetic:"):
        pid = ref[len("synthetic:") :]
        return _blank_summary(ref, "SYNTHETIC_PATIENT", pid.upper(), f"Synthetic Patient ({pid})")
    name = re.sub(r"^(local-file:|dev-)", "", ref, flags=re.I) or "Registered Patient"
    return _blank_summary(ref, "PROTOTYPE", f"PT-{_alnum(ref)[:6].upper() or 'DEMO'}", name)


async def resolve_patient_map(db: AsyncSession, refs: list[str]) -> dict[str, dict[str, Any]]:
    result = {ref: fallback_patient_summary(ref) for ref in refs}
    if not refs:
        return result
    mobile: dict[str, list[str]] = {}
    synthetic: dict[str, list[str]] = {}
    for ref in refs:
        if ref.startswith("mobile-user:"):
            pid = js_trim(ref[len("mobile-user:") :])
            if _UUID.match(pid):
                mobile.setdefault(pid, []).append(ref)
        elif ref.startswith("synthetic:"):
            pid = js_trim(ref[len("synthetic:") :])
            if pid:
                synthetic.setdefault(pid, []).append(ref)
        elif _UUID.match(ref):
            mobile.setdefault(ref, []).append(ref)
            synthetic.setdefault(ref, []).append(ref)
        elif js_trim(ref):
            synthetic.setdefault(js_trim(ref), []).append(ref)
    try:
        if mobile:
            users = (
                await db.execute(select(MobileUser).where(MobileUser.id.in_([uuid.UUID(i) for i in mobile])))
            ).scalars()
            for u in users:
                uid = str(u.id)
                for matched in mobile.get(uid) or [f"mobile-user:{uid}"]:
                    result[matched] = {
                        "patientRef": matched,
                        "patientType": "MOBILE_USER",
                        "patientCode": f"PT-{_alnum(uid)[:6].upper()}",
                        "fullName": u.full_name,
                        "age": u.age,
                        "gender": u.gender,
                        "phone": u.phone,
                        "district": u.district,
                        "state": u.state,
                        "preferredLanguage": u.preferred_language,
                        "abhaNumber": u.abha_number,
                    }
        if synthetic:
            ids = list(synthetic)
            uuids = [i for i in ids if _UUID.match(i)]
            cond: Any = SyntheticPatient.synthetic_patient_id.in_(ids)
            if uuids:
                cond = or_(cond, SyntheticPatient.id.in_([uuid.UUID(i) for i in uuids]))
            for p in (await db.execute(select(SyntheticPatient).where(cond))).scalars():
                for matched in [*(synthetic.get(p.synthetic_patient_id) or []), *(synthetic.get(str(p.id)) or [])]:
                    result[matched] = {
                        "patientRef": matched,
                        "patientType": "SYNTHETIC_PATIENT",
                        "patientCode": p.synthetic_patient_id,
                        "fullName": p.name,
                        "age": p.age,
                        "gender": p.gender,
                        "phone": p.phone_number,
                        "district": p.district,
                        "state": p.state,
                        "preferredLanguage": p.language,
                        "abhaNumber": None,
                    }
    except Exception as err:  # enrichment is best effort, as before
        logger.warning("Patient detail enrichment fallback used: %s", err)
    return result


def _review_required(r: Prescription) -> bool:
    return r.extraction_status == "REVIEW_REQUIRED" or r.verification_status == "UNVERIFIED"


async def worklist(db: AsyncSession, tenant_id: str, status: str | None) -> list[dict[str, Any]]:
    tid = uuid.UUID(tenant_id)
    rows = await _rows(
        db, Prescription.tenant_id == tid, *([Prescription.verification_status == status] if status else [])
    )
    all_rows = await _rows(db, Prescription.tenant_id == tid) if status else rows
    refs = list(dict.fromkeys(r.patient_ref for r in all_rows if r.patient_ref))
    patients = await resolve_patient_map(db, refs)
    stats: dict[str, dict[str, Any]] = {}
    for r in all_rows:
        s = stats.setdefault(
            r.patient_ref, {"totalSubmissions": 0, "pendingCount": 0, "verifiedCount": 0, "activePrescriptionId": None}
        )
        s["totalSubmissions"] += 1
        if r.verification_status in ("PENDING_VERIFICATION", "UNVERIFIED"):
            s["pendingCount"] += 1
        if r.verification_status == "VERIFIED":
            s["verifiedCount"] += 1
        if r.active_plan and r.verification_status == "VERIFIED":
            s["activePrescriptionId"] = str(r.id)
    out = []
    for r in rows:
        meds, invs = effective_medications(r), effective_investigations(r)
        out.append(
            {
                "id": str(r.id),
                "prescriptionCode": prescription_code(r.id),
                "patientRef": r.patient_ref,
                "patient": patients.get(r.patient_ref) or fallback_patient_summary(r.patient_ref),
                "patientStats": stats.get(r.patient_ref)
                or {"totalSubmissions": 1, "pendingCount": 0, "verifiedCount": 0, "activePrescriptionId": None},
                "prescriberName": r.prescriber_name,
                "prescriptionDate": js_iso(r.prescription_date),
                "medicationCount": len(meds),
                "medicationPreview": medication_preview(meds),
                "investigationCount": len(invs),
                "filename": r.filename,
                "sourceMimeType": r.source_mime_type,
                "extractionStatus": r.extraction_status,
                "verificationStatus": r.verification_status,
                "planRevision": r.plan_revision or 1,
                "activePlan": bool(r.active_plan),
                "reviewRequired": _review_required(r),
                "createdAt": js_iso(r.created_at),
                "updatedAt": js_iso(r.updated_at),
            }
        )
    return out


async def _find(
    db: AsyncSession, tenant_id: str, rid: str, *, lock: bool = False, source: bool = False
) -> Prescription:
    q = select(Prescription).where(Prescription.id == uuid.UUID(rid), Prescription.tenant_id == uuid.UUID(tenant_id))
    if source:
        q = q.options(undefer(Prescription.source_file))
    if lock:
        q = q.with_for_update()
    record = (await db.execute(q)).scalar_one_or_none()
    if record is None:
        raise not_found("PRESCRIPTION_NOT_FOUND", code="PRESCRIPTION_NOT_FOUND")
    return record


async def _audit(
    record: Prescription,
    identity: HostIdentity,
    correlation_id: str,
    action: str,
    details: dict[str, Any] | None = None,
) -> None:
    async with sessionmaker()() as audit_db:
        await log_event(
            audit_db,
            tenant_id=str(record.tenant_id),
            subject_abha_ref=record.patient_ref,
            speaker=identity.worker_role or None,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action=action,
            entity_name="Prescription",
            entity_id=str(record.id),
            details=details or None,
        )


async def worker_detail(
    db: AsyncSession, tenant_id: str, rid: str, identity: HostIdentity, correlation_id: str
) -> dict[str, Any]:
    record = await _find(db, tenant_id, rid)
    await _audit(record, identity, correlation_id, "prescription_verification_opened")
    patients = await resolve_patient_map(db, [record.patient_ref])
    rows = await _rows(
        db, Prescription.tenant_id == uuid.UUID(tenant_id), Prescription.patient_ref == record.patient_ref
    )
    history = []
    for item in rows or [record]:
        meds, invs = effective_medications(item), effective_investigations(item)
        history.append(
            {
                "id": str(item.id),
                "prescriptionCode": prescription_code(item.id),
                "planRevision": item.plan_revision or 1,
                "verificationStatus": item.verification_status,
                "extractionStatus": item.extraction_status,
                "activePlan": bool(item.active_plan),
                "reviewRequired": _review_required(item),
                "prescriberName": item.prescriber_name,
                "prescriptionDate": js_iso(item.prescription_date),
                "medicationCount": len(meds),
                "medicationPreview": medication_preview(meds),
                "investigationCount": len(invs),
                "verifiedBy": item.verified_by,
                "verifierRole": item.verifier_role,
                "verifiedAt": js_iso(item.verified_at),
                "createdAt": js_iso(item.created_at),
                "updatedAt": js_iso(item.updated_at),
            }
        )
    vm, vi = record.verified_medications, record.verified_investigations
    return {
        **patient_view(record),
        "prescriptionCode": prescription_code(record.id),
        "patientRef": record.patient_ref,
        "patient": patients.get(record.patient_ref) or fallback_patient_summary(record.patient_ref),
        "patientHistory": history,
        "prescriptionDate": js_iso(record.prescription_date),
        "prescriberName": record.prescriber_name,
        "sourceMimeType": record.source_mime_type,
        "extractedText": record.extracted_text or "",
        "extractedMedications": normalize_medication_rows(record.medications),
        "extractedInvestigations": normalize_investigation_rows(record.investigations),
        "verifiedMedications": normalize_medication_rows(vm) if isinstance(vm, list) and vm else None,
        "verifiedInvestigations": normalize_investigation_rows(vi) if isinstance(vi, list) and vi else None,
        "verificationNote": record.verification_note,
        "patientReviewReason": record.patient_review_reason,
        "verifiedBy": record.verified_by,
        "verifierRole": record.verifier_role,
        "verifiedAt": js_iso(record.verified_at),
    }


async def source(
    db: AsyncSession, tenant_id: str, rid: str, identity: HostIdentity, correlation_id: str
) -> tuple[bytes, str, str]:
    record = await _find(db, tenant_id, rid, source=True)
    if not record.source_file:
        raise not_found("PRESCRIPTION_SOURCE_NOT_FOUND")
    await _audit(record, identity, correlation_id, "prescription_source_opened")
    return record.source_file, record.source_mime_type or "application/octet-stream", record.filename


def changed_fields(record: Prescription) -> list[str]:
    fields: list[str] = []

    def compare(prefix: str, extracted: list[dict[str, Any]], verified: list[dict[str, Any]]) -> None:
        for index in range(max(len(extracted), len(verified))):
            before = extracted[index] if index < len(extracted) and extracted[index] else {}
            after = verified[index] if index < len(verified) and verified[index] else {}
            keys = list(dict.fromkeys([*before.keys(), *after.keys()]))
            for key in keys:
                if key == "confidence":
                    continue
                if not js_strict_equal(before.get(key), after.get(key)):
                    fields.append(f"{prefix}[{index}].{key}")

    compare("medications", record.medications, record.verified_medications or [])
    compare("investigations", record.investigations, record.verified_investigations or [])
    return fields


def _now_ms() -> datetime:
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


async def verify(
    db: AsyncSession, tenant_id: str, rid: str, dto: dict[str, Any], identity: HostIdentity, correlation_id: str
) -> dict[str, Any]:
    medications, investigations = dto["medications"], dto["investigations"]
    if not medications or any(not js_trim(m["medicationName"]) for m in medications):
        raise bad_request("VERIFIED_MEDICATION_REQUIRED")
    record = await _find(db, tenant_id, rid, lock=True)
    if record.verification_status in DECIDED:
        raise conflict("PRESCRIPTION_ALREADY_DECIDED")
    if record.extraction_status in ("FAILED", "REJECTED"):
        raise bad_request("PRESCRIPTION_NOT_VERIFIABLE")
    previous_status = record.verification_status
    previous = (
        await db.execute(
            select(Prescription)
            .where(
                Prescription.tenant_id == uuid.UUID(tenant_id),
                Prescription.patient_ref == record.patient_ref,
                Prescription.active_plan.is_(True),
            )
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if previous is not None and previous.id != record.id:
        previous.active_plan = False
        previous.verification_status = "SUPERSEDED"
        await db.flush()  # saved before the new plan, as in the old code (one active verified plan per patient)
        record.supersedes_prescription_id = previous.id
        record.plan_revision = previous.plan_revision + 1
    record.verified_medications = [{**m, "confidence": "WORKER_VERIFIED"} for m in medications]
    record.verified_investigations = [{**i, "confidence": "WORKER_VERIFIED"} for i in investigations]
    record.verification_status = "VERIFIED"
    record.active_plan = True
    record.verified_by = identity.external_id
    record.verifier_role = identity.worker_role
    record.verified_at = _now_ms()
    note = dto.get("note")
    record.verification_note = (js_trim(note) if isinstance(note, str) else None) or None
    record.patient_review_reason = None
    await db.flush()
    await push_notifications.enqueue_prescription_decision(PushStore(db), record)
    await db.commit()
    await db.refresh(record, ["updated_at"])
    if previous is not None and previous.id != record.id:
        await _audit(
            previous,
            identity,
            correlation_id,
            "prescription_superseded",
            {"previousVerificationStatus": "VERIFIED", "resultingVerificationStatus": "SUPERSEDED"},
        )
    changed = changed_fields(record)
    details = {
        "changedFields": changed,
        "previousVerificationStatus": previous_status,
        "resultingVerificationStatus": "VERIFIED",
    }
    if changed:
        await _audit(record, identity, correlation_id, "prescription_corrected", details)
    await _audit(record, identity, correlation_id, "prescription_verified", details)
    push_notifications.wake()
    return patient_view(record)


async def reject(
    db: AsyncSession,
    tenant_id: str,
    rid: str,
    dto: dict[str, Any],
    identity: HostIdentity,
    correlation_id: str,
    clearer_image: bool,
) -> dict[str, Any]:
    reason = dto.get("reason")
    if not (isinstance(reason, str) and js_trim(reason)):
        raise bad_request("DECISION_REASON_REQUIRED")
    record = await _find(db, tenant_id, rid, lock=True)
    if record.verification_status in DECIDED:
        raise conflict("PRESCRIPTION_ALREADY_DECIDED")
    previous_status = record.verification_status
    record.verification_status = "NEEDS_RESUBMISSION" if clearer_image else "REJECTED"
    record.active_plan = False
    record.verified_by = identity.external_id
    record.verifier_role = identity.worker_role
    record.verified_at = _now_ms()
    note = dto.get("note")
    record.verification_note = (js_trim(note) if isinstance(note, str) else None) or None
    record.patient_review_reason = js_trim(reason)
    await db.flush()
    await push_notifications.enqueue_prescription_decision(PushStore(db), record)
    await db.commit()
    await db.refresh(record, ["updated_at"])
    await _audit(
        record,
        identity,
        correlation_id,
        "prescription_resubmission_requested" if clearer_image else "prescription_rejected",
        {
            "reasonRecorded": True,
            "previousVerificationStatus": previous_status,
            "resultingVerificationStatus": record.verification_status,
        },
    )
    push_notifications.wake()
    return patient_view(record)


def approve() -> None:
    raise bad_request("LEGACY_PRESCRIPTION_APPROVAL_DISABLED")
