"""Synthetic (demo) patients and the patient-data providers.

Ported from:
  src/dev/synthetic-patient.service.ts
  src/dev/patient-data/{file,synthetic,mobile-user,composite}-patient-data.provider.ts

The providers resolve a session's subject reference ("synthetic:...", "local-file:...", "mobile-user:...") to one
patient record. Later modules (follow-ups, escalations, chat context) use `patient_by_reference`.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import not_found
from app.modules.auth.models import MobileUser
from app.modules.patients.models import SyntheticPatient, SyntheticPatientFeedback

logger = logging.getLogger("FilePatientDataProvider")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
PROFILE_KEYS = (
    "diagnoses",
    "medications",
    "labResults",
    "allergies",
    "prescriptions",
    "carePlans",
    "encounters",
    "scheduledEvents",
)


def empty_profile() -> dict[str, list[Any]]:
    return {k: [] for k in PROFILE_KEYS}


# ---- SyntheticPatientService ------------------------------------------------------------------------


async def list_patients(db: AsyncSession, tenant_id: str) -> list[SyntheticPatient]:
    rows = await db.execute(
        select(SyntheticPatient)
        .where(SyntheticPatient.tenant_id == uuid.UUID(tenant_id))
        .order_by(SyntheticPatient.updated_at.desc())
    )
    return list(rows.scalars())


async def get_patient(db: AsyncSession, tenant_id: str, patient_id: str) -> SyntheticPatient:
    tid = uuid.UUID(tenant_id)
    patient = None
    if _UUID.match(patient_id):
        patient = (
            await db.execute(
                select(SyntheticPatient).where(
                    SyntheticPatient.id == uuid.UUID(patient_id), SyntheticPatient.tenant_id == tid
                )
            )
        ).scalar_one_or_none()
    if patient is None:
        patient = (
            await db.execute(
                select(SyntheticPatient).where(
                    SyntheticPatient.synthetic_patient_id == patient_id, SyntheticPatient.tenant_id == tid
                )
            )
        ).scalar_one_or_none()
    if patient is None and patient_id == "synth-patient-001":
        patient = SyntheticPatient(
            tenant_id=tid,
            synthetic_patient_id="synth-patient-001",
            name="Vijay Chauhan",
            age=61,
            gender="male",
            state="Himachal Pradesh",
            district="Solan",
            city="Solan",
            locality="Solan",
            language="hi",
            timezone="Asia/Kolkata",
            clinical_profile={
                "diagnoses": [{"name": "Type 2 diabetes mellitus"}, {"name": "Essential hypertension"}],
                "medications": [
                    {"name": "Metformin 500mg tablet", "dosage": "1 tablet twice daily after meals"},
                    {"name": "Telmisartan 40mg tablet", "dosage": "1 tablet once daily in the morning"},
                ],
                "labResults": [
                    {"name": "HbA1c", "value": "7.8", "unit": "%"},
                    {"name": "Blood Pressure", "value": "142/88", "unit": "mmHg"},
                ],
            },
        )
        db.add(patient)
        await db.commit()
        await db.refresh(patient)
    if patient is None:
        raise not_found("SYNTHETIC_PATIENT_NOT_FOUND")
    return patient


async def get_by_reference(db: AsyncSession, tenant_id: str, reference: str) -> SyntheticPatient | None:
    raw = re.sub(r"^synthetic:", "", reference)
    tid = uuid.UUID(tenant_id)
    patient = (
        await db.execute(
            select(SyntheticPatient).where(
                SyntheticPatient.tenant_id == tid, SyntheticPatient.synthetic_patient_id == raw
            )
        )
    ).scalar_one_or_none()
    if patient is None and _UUID.match(raw):
        patient = (
            await db.execute(
                select(SyntheticPatient).where(SyntheticPatient.tenant_id == tid, SyntheticPatient.id == uuid.UUID(raw))
            )
        ).scalar_one_or_none()
    return patient


_WRITABLE = {k: v for k, v in SyntheticPatient.FIELDS.items() if k not in ("createdAt", "updatedAt")}


def _assign(patient: SyntheticPatient, values: dict[str, Any]) -> dict[str, Any]:
    """TypeORM create()/Object.assign(): known columns are set; returns the keys that are not columns."""
    extra = {}
    for key, value in values.items():
        attr = _WRITABLE.get(key)
        if attr is None:
            extra[key] = value
            continue
        if key == "id" or key == "tenantId":
            value = uuid.UUID(str(value))
        elif key == "dateOfBirth" and isinstance(value, str):
            value = date.fromisoformat(value[:10])
        elif key == "age" and isinstance(value, str) and value.strip().lstrip("-").isdigit():
            value = int(value)
        setattr(patient, attr, value)
    return extra


async def create_patient(db: AsyncSession, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
    synthetic_id = (
        (data.get("syntheticPatientId") or "").strip() if isinstance(data.get("syntheticPatientId"), str) else ""
    )
    patient = SyntheticPatient()
    _assign(patient, {k: v for k, v in data.items() if k in _WRITABLE})
    patient.tenant_id = uuid.UUID(tenant_id)
    patient.synthetic_patient_id = synthetic_id or f"dev-{uuid.uuid4()}"
    patient.clinical_profile = data.get("clinicalProfile") or {}
    patient.phone_number = data.get("phoneNumber") or None
    db.add(patient)
    await db.commit()
    await db.refresh(patient)
    out = patient.to_json()
    # TypeORM save() re-reads only generated/default columns after an INSERT; every other property keeps the value
    # it was given (so a number sent for `name` comes back as a number, while the stored text is "123").
    for key, value in data.items():
        if key in _WRITABLE and key not in _DB_DEFAULT_COLUMNS and key not in ("phoneNumber", "syntheticPatientId"):
            out[key] = value
    out["phoneNumber"] = data.get("phoneNumber") or None  # `input.phoneNumber || null`, echoed as given
    return out


# synthetic_patients columns with a database default (contract/schema.sql): reloaded by TypeORM after an INSERT
_DB_DEFAULT_COLUMNS = {"id", "language", "clinicalProfile", "createdAt", "updatedAt", "timezone"}


async def update_patient(db: AsyncSession, tenant_id: str, patient_id: str, data: dict[str, Any]) -> dict[str, Any]:
    patient = await get_patient(db, tenant_id, patient_id)
    extra = _assign(patient, data)
    await db.commit()
    await db.refresh(patient)
    out = patient.to_json()
    # Object.assign + save(): after an UPDATE TypeORM re-reads only @UpdateDateColumn; assigned values echo as sent.
    for key, value in data.items():
        if key in _WRITABLE and key != "updatedAt":
            out[key] = value
    return {**out, **extra}


async def remove_patient(db: AsyncSession, tenant_id: str, patient_id: str) -> None:
    patient = await get_patient(db, tenant_id, patient_id)
    await db.delete(patient)
    await db.commit()


async def record_feedback(db: AsyncSession, tenant_id: str, data: dict[str, Any]) -> None:
    db.add(
        SyntheticPatientFeedback(
            tenant_id=uuid.UUID(tenant_id),
            synthetic_patient_id=data.get("syntheticPatientId"),
            session_id=uuid.UUID(str(data.get("sessionId"))),
            response_id=data.get("responseId") or None,
            helpful=data.get("helpful"),
            reason=data.get("reason") or None,
        )
    )
    await db.commit()


# ---- patient-data providers -------------------------------------------------------------------------


def _summary(p: SyntheticPatient) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "name": p.name,
        "age": p.age,
        "gender": p.gender,
        "language": p.language,
        "state": p.state,
        "district": p.district,
        "timezone": p.timezone,
        "source": "synthetic",
    }


def synthetic_record(p: SyntheticPatient) -> dict[str, Any]:
    profile = p.clinical_profile or {}
    return {
        **_summary(p),
        "clinicalProfile": {k: profile[k] if isinstance(profile.get(k), list) else [] for k in PROFILE_KEYS},
    }


def _mobile_record(u: MobileUser) -> dict[str, Any]:
    return {
        "id": str(u.id),
        "name": u.full_name,
        "age": u.age,
        "gender": u.gender,
        "language": u.preferred_language,
        "state": u.state,
        "district": u.district,
        "timezone": "Asia/Kolkata",
        "source": "mobile-profile",
        "clinicalProfile": empty_profile(),
    }


class FilePatients:
    """FilePatientDataProvider: local prototype FHIR bundle export, loaded once per process."""

    _dataset: tuple[dict[str, dict[str, Any]], list[dict[str, Any]]] | None = None

    @classmethod
    def load(cls) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        if cls._dataset is None:
            cls._dataset = cls._load()
        return cls._dataset

    @staticmethod
    def _obj(v: Any) -> dict[str, Any]:
        return v if isinstance(v, dict) else {}

    @classmethod
    def _arr(cls, v: Any) -> list[dict[str, Any]]:
        return [cls._obj(x) for x in v] if isinstance(v, list) else []

    @staticmethod
    def _text(v: Any, fallback: str = "") -> str:
        return v.strip() if isinstance(v, str) else fallback

    @classmethod
    def _code(cls, v: Any) -> str:
        o = cls._obj(v)
        coding = cls._obj((cls._arr(o.get("coding")) or [{}])[0])
        return cls._text(o.get("text")) or cls._text(coding.get("display")) or cls._text(coding.get("code"))

    @classmethod
    def _date(cls, v: Any) -> str | None:
        return cls._text(v) or None

    @classmethod
    def _load(cls) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        s = get_settings()
        if not s.local_patient_summary_path or not s.local_patient_bundles_path:
            logger.warning("Local patient dataset is not configured; patient selection is unavailable.")
            return {}, []
        try:
            summaries = cls._arr(json.loads(Path(s.local_patient_summary_path).read_text("utf-8")))
            bundles = cls._arr(json.loads(Path(s.local_patient_bundles_path).read_text("utf-8")))
        except Exception as exc:
            logger.error("Local patient dataset could not be loaded: %s", exc)
            return {}, []
        by_id: dict[str, dict[str, Any]] = {}
        for bundle in bundles:
            patient = next(
                (
                    cls._obj(e.get("resource"))
                    for e in cls._arr(bundle.get("entry"))
                    if cls._text(cls._obj(e.get("resource")).get("resourceType")) == "Patient"
                ),
                None,
            )
            pid = cls._text(patient.get("id")) if patient else ""
            if pid:
                by_id[pid] = bundle
        patients: dict[str, dict[str, Any]] = {}
        for summary in summaries:
            pid = cls._text(summary.get("id"))
            if not pid or pid in patients or pid not in by_id:
                continue
            age = summary.get("age")
            patients[pid] = {
                "id": pid,
                "name": cls._text(summary.get("name"), "Local patient"),
                "age": age if isinstance(age, int | float) and not isinstance(age, bool) else None,
                "gender": cls._text(summary.get("gender")),
                "language": cls._text(summary.get("language"), "en"),
                "state": cls._text(summary.get("state")),
                "district": cls._text(summary.get("district")),
                "source": "local-file",
                "clinicalProfile": cls._profile(by_id[pid]),
            }
        listed = sorted(
            ({k: v for k, v in p.items() if k != "clinicalProfile"} for p in patients.values()),
            key=lambda p: p["name"].casefold(),
        )
        listed = [{k: v for k, v in p.items() if v is not None} for p in listed]
        logger.info("Loaded %s local prototype patient records.", len(patients))
        return patients, listed

    @classmethod
    def _profile(cls, bundle: dict[str, Any]) -> dict[str, Any]:
        profile = empty_profile()
        for r in (cls._obj(e.get("resource")) for e in cls._arr(bundle.get("entry"))):
            kind = cls._text(r.get("resourceType"))
            if kind == "Condition":
                name = cls._code(r.get("code"))
                if name:
                    profile["diagnoses"].append(
                        {
                            "name": name,
                            "status": cls._code(r.get("clinicalStatus")) or "active",
                            "onsetDate": cls._date(r.get("onsetDateTime")),
                        }
                    )
            elif kind == "MedicationStatement":
                name = cls._code(r.get("medicationCodeableConcept"))
                dosage = cls._text(cls._obj((cls._arr(r.get("dosage")) or [{}])[0]).get("text")) or None
                if name:
                    profile["medications"].append(
                        {
                            "name": name,
                            "dosage": dosage,
                            "frequency": dosage,
                            "route": None,
                            "status": cls._text(r.get("status"), "active"),
                        }
                    )
            elif kind == "Observation":
                name = cls._code(r.get("code"))
                q = cls._obj(r.get("valueQuantity"))
                value = q.get("value")
                if name and (
                    isinstance(value, str) or (isinstance(value, int | float) and not isinstance(value, bool))
                ):
                    interp = cls._code(cls._obj((cls._arr(r.get("interpretation")) or [{}])[0])) or None
                    num = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
                    profile["labResults"].append(
                        {
                            "name": name,
                            "value": num,
                            "unit": cls._text(q.get("unit")) or cls._text(q.get("code")),
                            "sourceInterpretation": interp,
                            "observationDate": cls._date(r.get("effectiveDateTime")),
                        }
                    )
            elif kind == "CarePlan":
                acts = cls._arr(r.get("activity"))
                profile["carePlans"].append(
                    {
                        "category": cls._code((cls._arr(r.get("category")) or [{}])[0]),
                        "status": cls._text(r.get("status")),
                        "activities": [
                            d for d in (cls._text(cls._obj(a.get("detail")).get("description")) for a in acts) if d
                        ],
                    }
                )
                for a in acts:
                    d = cls._obj(a.get("detail"))
                    # The old code also tries scheduledTiming.event[0], but its asArray() turns those strings into {},
                    # so only scheduledPeriod.start ever yields a date. Kept as is.
                    due = cls._date(cls._obj(d.get("scheduledPeriod")).get("start"))
                    if due:
                        profile["scheduledEvents"].append(
                            {
                                "id": cls._text(d.get("id")) or None,
                                "type": "CLINICAL_REVIEW",
                                "title": cls._text(d.get("description"), "Clinical follow-up"),
                                "dueDate": due,
                                "condition": cls._code((cls._arr(r.get("category")) or [{}])[0]) or None,
                                "source": "FHIR_CARE_PLAN",
                            }
                        )
            elif kind == "Appointment":
                due = cls._date(r.get("start"))
                if due:
                    profile["scheduledEvents"].append(
                        {
                            "id": cls._text(r.get("id")) or None,
                            "type": "CHECKUP",
                            "title": cls._code((cls._arr(r.get("serviceType")) or [{}])[0]) or "Clinical follow-up",
                            "dueDate": due,
                            "source": "FHIR_APPOINTMENT",
                        }
                    )
            elif kind == "ServiceRequest":
                due = cls._date(r.get("occurrenceDateTime")) or cls._date(
                    cls._obj(r.get("occurrencePeriod")).get("start")
                )
                if due:
                    profile["scheduledEvents"].append(
                        {
                            "id": cls._text(r.get("id")) or None,
                            "type": "LAB_REVIEW",
                            "title": cls._code(r.get("code")) or "Clinical investigation review",
                            "dueDate": due,
                            "source": "FHIR_SERVICE_REQUEST",
                        }
                    )
            elif kind == "Encounter":
                etype = cls._code((cls._arr(r.get("type")) or [{}])[0]) or cls._text(
                    cls._obj(r.get("class")).get("display")
                )
                status = cls._text(r.get("status"))
                period = cls._obj(r.get("period"))
                start, end = cls._date(period.get("start")), cls._date(period.get("end"))
                profile["encounters"].append({"type": etype, "status": status, "start": start, "end": end})
                if start and status.lower() in ("planned", "booked", "arrived"):
                    profile["scheduledEvents"].append(
                        {
                            "id": cls._text(r.get("id")) or None,
                            "type": "CHECKUP",
                            "title": etype or "Clinical follow-up",
                            "dueDate": start,
                            "source": "FHIR_ENCOUNTER",
                        }
                    )
        return profile


def file_patients() -> list[dict[str, Any]]:
    return FilePatients.load()[1]


def file_patient(patient_id: str) -> dict[str, Any] | None:
    return FilePatients.load()[0].get(patient_id)


async def patient_by_reference(db: AsyncSession, tenant_id: str, reference: str) -> dict[str, Any] | None:
    """CompositePatientDataProvider.getPatientByReference"""
    if reference.startswith("mobile-user:"):
        raw = reference[len("mobile-user:") :]
        if not _UUID.match(raw):
            raise ValueError(f'invalid input syntax for type uuid: "{raw}"')
        user = (
            await db.execute(
                select(MobileUser).where(
                    MobileUser.id == uuid.UUID(raw),
                    MobileUser.tenant_id == uuid.UUID(tenant_id),
                    MobileUser.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        return _mobile_record(user) if user else None
    if reference.startswith("local-file:"):
        return file_patient(reference[len("local-file:") :])
    if reference.startswith("synthetic:"):
        p = await get_by_reference(db, tenant_id, reference)
        return synthetic_record(p) if p else None
    found = file_patient(reference)
    if found:
        return found
    try:
        return synthetic_record(await get_patient(db, tenant_id, reference))
    except Exception:
        return None
