"""Clinical follow-ups (date-driven reminders and attendance). Ported from src/follow-ups/follow-up.service.ts."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Date, DateTime, func, select, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.db import NodeString as String
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.modules.patients.service import patient_by_reference
from app.modules.sessions.models import Session


class ClinicalFollowUpAttendance(Base):
    """src/database/entities/clinical-follow-up-attendance.entity.ts"""

    __tablename__ = "clinical_follow_up_attendance"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column("tenantId", UUID(as_uuid=True))
    patient_ref: Mapped[str] = mapped_column("patientRef", String)
    event_id: Mapped[str] = mapped_column("eventId", String)
    due_date: Mapped[date] = mapped_column("dueDate", Date)
    date_source: Mapped[str] = mapped_column("dateSource", String)
    attendance_status: Mapped[str] = mapped_column("attendanceStatus", String)
    responded_at: Mapped[datetime] = mapped_column("respondedAt", DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True), server_default=func.now())


def now() -> datetime:
    """Overridable in tests (the old service exposes a protected now() for the same reason)."""
    return datetime.now(UTC)


def _local_date(moment: datetime, tz: str) -> str:
    try:
        return moment.astimezone(ZoneInfo(tz)).date().isoformat()
    except (ZoneInfoNotFoundError, ValueError):
        return moment.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()


def _normalized_date(value: Any) -> str | None:
    candidate = value[:10] if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", candidate):
        return None
    try:
        date.fromisoformat(candidate)
    except ValueError:
        return None
    return candidate


def _add_days(d: str, days: int) -> str:
    return (date.fromisoformat(d) + timedelta(days=days)).isoformat()


def _days_between(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _opaque_id(identity: str) -> str:
    return "cfu_" + hashlib.sha256(identity.encode()).hexdigest()[:24]


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _explicit(event: dict[str, Any]) -> dict[str, Any] | None:
    due = _normalized_date(event.get("dueDate"))
    if not due or not event["title"].strip():  # a missing title fails here, as in the old code
        return None
    etype = event.get("type")
    ident = (
        event.get("id") or f"{etype}|{event['title']}|{due}|{event.get('condition') or ''}|{event.get('source') or ''}"
    )
    out: dict[str, Any] = {
        "id": _opaque_id(ident),
        "type": etype,
        "title": event["title"].strip(),
        "dueDate": due,
        "dateSource": "EXPLICIT",
    }
    cond = _text(event.get("condition"))
    if cond:
        out["condition"] = cond
    guidance = _text(event.get("guidance"))
    if guidance:
        out["guidance"] = guidance
    return out


def _derived(profile: dict[str, Any], today: str, explicit: list[dict[str, Any]]) -> dict[str, Any] | None:
    completed = []
    for enc in profile.get("encounters") or []:
        status = _text(enc.get("status")).lower()
        d = _normalized_date(enc.get("end")) or _normalized_date(enc.get("start"))
        if d and status in ("finished", "completed", "closed") and d <= today:
            completed.append({"date": d, "type": _text(enc.get("type"))})
    completed.sort(key=lambda e: e["date"], reverse=True)
    if not completed:
        return None
    latest = completed[0]
    condition = latest["type"] or None
    has_review = any(
        e["type"] in ("CLINICAL_REVIEW", "CHECKUP")
        and (not e.get("condition") or not condition or e["condition"].lower() == condition.lower())
        for e in explicit
    )
    if has_review:
        return None
    out: dict[str, Any] = {
        "id": _opaque_id(f"derived-30-day|{latest['date']}|{condition or ''}"),
        "type": "CLINICAL_REVIEW",
        "title": f"{condition} follow-up" if condition else "Clinical follow-up",
        "dueDate": _add_days(latest["date"], 30),
        "dateSource": "DERIVED_30_DAY",
    }
    if condition:
        out["condition"] = condition
    return out


def _to_follow_up(
    event: dict[str, Any], today: str, record: ClinicalFollowUpAttendance | None
) -> dict[str, Any] | None:
    days = _days_between(today, event["dueDate"])
    if days == -1 and record is None:
        return {
            **event,
            "daysUntil": days,
            "status": "ATTENDANCE_CHECK",
            "attendanceStatus": "PENDING",
            "requiresAttendanceCheck": True,
        }
    if days < 0 or days > 7:
        return None
    status = "DUE_TODAY" if days == 0 else "DUE_TOMORROW" if days == 1 else "UPCOMING"
    return {
        **event,
        "daysUntil": days,
        "status": status,
        "attendanceStatus": record.attendance_status if record else "PENDING",
        "requiresAttendanceCheck": False,
    }


class FollowUpStore:
    """Data access for the follow-up rules. The default reads Postgres; tests pass a fake (the old Jest tests mock
    the same session and attendance repositories and the patient-data provider)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def session(self, tenant_id: str, session_id: str) -> Session | None:
        query = select(Session).where(Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(tenant_id))
        return (await self.db.execute(query)).scalar_one_or_none()

    async def patient(self, tenant_id: str, reference: str) -> dict[str, Any] | None:
        return await patient_by_reference(self.db, tenant_id, reference)

    async def records(self, tenant_id: str, patient_ref: str) -> list[ClinicalFollowUpAttendance]:
        query = select(ClinicalFollowUpAttendance).where(
            ClinicalFollowUpAttendance.tenant_id == uuid.UUID(tenant_id),
            ClinicalFollowUpAttendance.patient_ref == patient_ref,
        )
        return list((await self.db.execute(query)).scalars())

    async def prior(self, tenant_id: str, patient_ref: str, event_id: str) -> ClinicalFollowUpAttendance | None:
        query = (
            select(ClinicalFollowUpAttendance)
            .where(
                ClinicalFollowUpAttendance.tenant_id == uuid.UUID(tenant_id),
                ClinicalFollowUpAttendance.patient_ref == patient_ref,
                ClinicalFollowUpAttendance.event_id == event_id,
            )
            .limit(1)
        )
        return (await self.db.execute(query)).scalar_one_or_none()

    async def save(self, record: ClinicalFollowUpAttendance) -> None:
        self.db.add(record)
        await self.db.commit()


def _iso(d: date | str) -> str:
    return d if isinstance(d, str) else d.isoformat()


def build_follow_ups(
    profile: dict[str, Any], today: str, records: list[ClinicalFollowUpAttendance]
) -> list[dict[str, Any]]:
    """The rules: explicit events, the derived 30-day review, the 7-day window and the next-day attendance check."""
    explicit = [e for e in (_explicit(ev) for ev in profile.get("scheduledEvents") or []) if e]
    derived = _derived(profile, today, explicit)
    events = [*explicit, derived] if derived else explicit
    by_key = {f"{r.event_id}|{_iso(r.due_date)}": r for r in records}
    follow_ups = [f for f in (_to_follow_up(e, today, by_key.get(f"{e['id']}|{e['dueDate']}")) for e in events) if f]
    follow_ups.sort(key=lambda f: (f["dueDate"], f["title"]))
    return follow_ups


async def _resolve(store: FollowUpStore, tenant_id: str, session_id: str, external_id: str | None) -> dict[str, Any]:
    session = await store.session(tenant_id, session_id)
    if session is None:
        raise not_found("SESSION_NOT_FOUND")
    if external_id and session.external_id != external_id:
        raise forbidden("TENANT_ACCESS_DENIED")
    patient = await store.patient(tenant_id, session.subject_abha_ref)
    if not patient:
        raise not_found("PATIENT_CONTEXT_NOT_FOUND", code="PATIENT_CONTEXT_NOT_FOUND")
    today = _local_date(now(), patient.get("timezone") or "Asia/Kolkata")
    records = await store.records(tenant_id, session.subject_abha_ref)
    return {
        "patient": patient,
        "patientRef": session.subject_abha_ref,
        "followUps": build_follow_ups(patient["clinicalProfile"], today, records),
        "records": records,
    }


async def list_for_session(
    store: FollowUpStore, tenant_id: str, session_id: str, external_id: str | None = None
) -> dict[str, Any]:
    resolved = await _resolve(store, tenant_id, session_id, external_id)
    tz = resolved["patient"].get("timezone") or "Asia/Kolkata"
    return {
        "asOfDate": _local_date(now(), tz),
        "timezone": tz,
        "followUps": resolved["followUps"],
        "progress": {
            "completedFollowUpCount": sum(1 for r in resolved["records"] if r.attendance_status == "COMPLETED")
        },
    }


def _attendance_response(follow_up_id: str, status: str, guidance: str | None = None) -> dict[str, Any]:
    message = (
        "Thanks for confirming your clinical follow-up. Please continue following the advice given during your visit."
        if status == "COMPLETED"
        else guidance
        or "Your follow-up was missed. Please contact your care team or usual facility to arrange the next "
        "appropriate review."
    )
    return {"followUpId": follow_up_id, "attendanceStatus": status, "message": message}


async def record_attendance(
    store: FollowUpStore,
    tenant_id: str,
    session_id: str,
    follow_up_id: str,
    attended: bool,
    external_id: str | None = None,
) -> dict[str, Any]:
    resolved = await _resolve(store, tenant_id, session_id, external_id)
    requested = "COMPLETED" if attended else "MISSED"
    prior = await store.prior(tenant_id, resolved["patientRef"], follow_up_id)
    if prior is not None:
        if prior.attendance_status == requested:
            return _attendance_response(follow_up_id, requested)
        raise conflict("FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED")
    follow_up = next(
        (f for f in resolved["followUps"] if f["id"] == follow_up_id and f["requiresAttendanceCheck"]), None
    )
    if follow_up is None:
        raise bad_request("FOLLOW_UP_ATTENDANCE_NOT_ELIGIBLE")
    await store.save(
        ClinicalFollowUpAttendance(
            tenant_id=uuid.UUID(tenant_id),
            patient_ref=resolved["patientRef"],
            event_id=follow_up["id"],
            due_date=date.fromisoformat(follow_up["dueDate"]),
            date_source=follow_up["dateSource"],
            attendance_status=requested,
            responded_at=now(),
        )
    )
    return _attendance_response(follow_up_id, requested, follow_up.get("guidance"))
