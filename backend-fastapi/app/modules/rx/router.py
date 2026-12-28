"""Routes of the prescription module, all under /rx (the backend adds /api/v1). Off (404) unless RX_ENABLED=true.

Page:     GET /rx/review (staff: review screen, Patients, Staff and Log tabs)
Staff:    POST /rx/auth/login, GET /rx/auth/me, POST /rx/auth/password; /rx/admin/... (X-Rx-Auth): prescriptions,
          lines, follow-ups, decisions, medicine names, patients (list, reset MPIN, on/off); staff accounts and audit
          log (admins)
Patients: POST /rx/patient/signup, POST /rx/patient/login, GET /rx/patient/me, POST /rx/patient/mpin,
          GET /rx/patient/prescriptions (Authorization: Bearer <patient token>)
Upload:   POST /rx/uploads (the signed-in patient, or staff with patient_id for testing)
Errors are answered here as {"detail": "..."} (the backend's own error body replaces messages with a generic one).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Security
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile  # what request.form() returns (FastAPI's is a subclass)

from app.core.db import get_db

from . import auth, pipeline, store
from . import settings as cfg
from .auth import RxError, Staff
from .schema import ensure_schema

router = APIRouter()

# For the API documentation (Swagger "Authorize" and request bodies, 2026-12-28). The schemes do not check anything
# (auto_error=False): the routes check the tokens themselves, so behaviour is unchanged.
_staff_scheme = APIKeyHeader(
    name="X-Rx-Auth", auto_error=False, scheme_name="RxStaff", description="Staff token from POST /api/v1/rx/auth/login"
)
_patient_scheme = HTTPBearer(
    auto_error=False, scheme_name="RxPatient", description="Patient token from POST /api/v1/rx/patient/login or /signup"
)
StaffAuth = Annotated[str | None, Security(_staff_scheme)]
PatientAuth = Annotated[HTTPAuthorizationCredentials | None, Security(_patient_scheme)]


def json_body(model: type[BaseModel]) -> dict[str, Any]:
    """openapi_extra describing a JSON body the route reads itself (with body(request, model))."""
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": model.model_json_schema()}}}}


UPLOAD_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["photo"],
                    "properties": {
                        "photo": {"type": "string", "format": "binary", "description": "Photo of the prescription"},
                        "patient_id": {"type": "integer", "description": "Only for staff uploads (X-Rx-Auth)"},
                    },
                }
            }
        },
    }
}
STATIC = Path(__file__).parent / "static"
SLOTS = ("morning", "afternoon", "night", "any")
KINDS = ("home", "as_needed", "history", "clinic", "anm_sets", "crossed_out", "removed")
CONDITIONS = ("htn", "dm", "both", "neither", "not_known")
OPEN = ("awaiting_verification", "not_sent")
IST = timezone(timedelta(hours=5, minutes=30))
PAGE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
LINE_COLS = (
    "id, n, source, written, name, suggested_name, display_name, form, strength, line_status, kind, slots, dose_unit,"
    " days, food, notes, flags, ai, confidence, checked, checked_by, checked_at, ai_name, name_corrected_by,"
    " name_corrected_at, score, as_read"
)
RX_COLS = (
    "p.id, p.patient_id, COALESCE(pt.code, '…' || right(pt.phone, 4)) AS patient_code,"
    " pt.name AS patient_name, p.uploaded_at, p.uploaded_via, p.status,"
    " p.quality, p.mask, p.reading, p.error, p.condition, p.decided_by, p.decided_at, p.decision_note, p.active,"
    " p.masked IS NOT NULL AS has_masked, p.hidden"
)


def answers[**P](fn: Callable[P, Awaitable[Any]]) -> Callable[P, Awaitable[Any]]:
    """Our own error replies, and nothing at all while the module is off."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
        if not cfg.enabled():
            return JSONResponse({"detail": "Not found"}, status_code=404)
        try:
            return await fn(*args, **kwargs)
        except RxError as exc:
            return JSONResponse({"detail": exc.message}, status_code=exc.status)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors(include_url=False, include_context=False)}, status_code=422)

    return wrapper


async def ready(db: AsyncSession) -> None:
    await ensure_schema(db)
    pipeline.ensure_worker()


async def signed_in(request: Request, db: AsyncSession) -> Staff:
    await ready(db)
    return await auth.staff_from_token(db, request.headers.get("x-rx-auth"))


async def body(request: Request, model: type[BaseModel]) -> Any:
    try:
        data = await request.json()
    except ValueError as exc:
        raise RxError(400, "Send JSON") from exc
    return model.model_validate(data)


def _ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "-")


# ================================================================== pages
@router.get("/rx/review", include_in_schema=False)
@answers
async def review_page() -> Response:
    """Staff: review screen, Patients tab, Staff tab (admins)."""
    return FileResponse(STATIC / "review.html", media_type="text/html", headers=PAGE_HEADERS)


# ================================================================== sign-in
class Login(BaseModel):
    login: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


@router.post("/rx/auth/login", openapi_extra=json_body(Login))
@answers
async def login(request: Request, db: AsyncSession = Depends(get_db)) -> Any:
    await ready(db)
    b: Login = await body(request, Login)
    token, staff = await auth.login(db, b.login, b.password, _ip(request))
    return {"token": token, "staff": {"name": staff.name, "login": staff.login, "role": staff.role}}


@router.get("/rx/auth/me")
@answers
async def me(request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    staff = await signed_in(request, db)
    return {"name": staff.name, "login": staff.login, "role": staff.role}


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


@router.post("/rx/auth/password", openapi_extra=json_body(PasswordChange))
@answers
async def change_password(request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    """Change your own password; signs you out everywhere (sign in again with the new one)."""
    staff = await signed_in(request, db)
    b: PasswordChange = await body(request, PasswordChange)
    row = await store.one(db, "SELECT password_hash FROM rx_staff WHERE id = :id", {"id": staff.id})
    if not row or not auth.password_ok(b.current, row["password_hash"]):
        raise RxError(400, "The current password is wrong")
    auth.check_new_password(b.new)
    await store.run(
        db,
        "UPDATE rx_staff SET password_hash = :h, token_version = token_version + 1 WHERE id = :id",
        {"h": auth.hash_password(b.new), "id": staff.id},
    )
    await store.event(db, staff.label, "staff", staff.id, "password_changed")
    await db.commit()
    return {"ok": True}


# ================================================================== patients: sign-in (for the app)
class PatientSignup(BaseModel):
    phone: str = Field(max_length=20)  # checked by auth.normalise_phone (friendly message)
    name: str = Field(min_length=2, max_length=100)
    mpin: str = Field(max_length=12)  # checked by auth.check_mpin


class PatientLogin(BaseModel):
    phone: str = Field(max_length=20)  # checked by auth.normalise_phone (friendly message)
    mpin: str = Field(max_length=12)  # checked by auth.check_mpin


def _patient_view(p: auth.Patient) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "phone": p.phone}


@router.post("/rx/patient/signup", status_code=201, openapi_extra=json_body(PatientSignup))
@answers
async def patient_signup(request: Request, db: AsyncSession = Depends(get_db)) -> Any:
    """A new patient account: mobile number, name, 4- or 6-digit MPIN. Returns a token (30 days)."""
    await ready(db)
    b: PatientSignup = await body(request, PatientSignup)
    token, patient = await auth.patient_signup(db, b.phone, b.name, b.mpin, _ip(request))
    return JSONResponse({"token": token, "patient": _patient_view(patient)}, status_code=201)


@router.post("/rx/patient/login", openapi_extra=json_body(PatientLogin))
@answers
async def patient_login(request: Request, db: AsyncSession = Depends(get_db)) -> Any:
    await ready(db)
    b: PatientLogin = await body(request, PatientLogin)
    token, patient = await auth.patient_login(db, b.phone, b.mpin, _ip(request))
    return {"token": token, "patient": _patient_view(patient)}


async def patient_signed_in(request: Request, db: AsyncSession) -> auth.Patient:
    await ready(db)
    return await auth.patient_from_token(db, request.headers.get("authorization"))


@router.get("/rx/patient/me")
@answers
async def patient_me(request: Request, _patient: PatientAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    return _patient_view(await patient_signed_in(request, db))


class MpinChange(BaseModel):
    current: str = Field(max_length=12)
    new: str = Field(max_length=12)


@router.post("/rx/patient/mpin", openapi_extra=json_body(MpinChange))
@answers
async def patient_change_mpin(
    request: Request, _patient: PatientAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """Change the MPIN; signs the patient out on other phones (the app signs in again with the new MPIN)."""
    patient = await patient_signed_in(request, db)
    b: MpinChange = await body(request, MpinChange)
    row = await store.one(db, "SELECT mpin_hash FROM rx_patients WHERE id = :id", {"id": patient.id})
    if not row or not auth.password_ok(b.current, row["mpin_hash"] or ""):
        raise RxError(400, "The current MPIN is wrong")
    auth.check_mpin(b.new)
    await store.run(
        db,
        "UPDATE rx_patients SET mpin_hash = :h, token_version = token_version + 1 WHERE id = :id",
        {"h": auth.hash_password(b.new), "id": patient.id},
    )
    await store.event(db, patient.label, "patient", patient.id, "patient_mpin_changed")
    await db.commit()
    return {"ok": True}


# ================================================================== upload
PATIENT_STATUS = {  # what the patient is told (draft wording, needs Dr. Garima's sign-off)
    "uploaded": "received",
    "masking": "received",
    "reading": "received",
    "awaiting_verification": "received",
    "not_sent": "received",
    "failed": "received",
    "verified": "checked",
    "rejected": "talk_to_anm",
    "clearer_photo_requested": "send_clearer",
}


@router.post("/rx/uploads", openapi_extra=UPLOAD_BODY)
@answers
async def upload(
    request: Request, _patient: PatientAuth = None, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """A photo (form field "photo") from the signed-in patient (Authorization: Bearer <patient token>), or from
    signed-in staff for a patient (X-Rx-Auth + form field "patient_id", for testing)."""
    await ready(db)
    limit = cfg.max_upload_mb() * 1024 * 1024
    too_large = RxError(413, f"The photo is too large (more than {cfg.max_upload_mb()} MB)")
    if int(request.headers.get("content-length") or 0) > limit + 64 * 1024:
        raise too_large
    if request.headers.get("x-rx-auth"):
        staff = await auth.staff_from_token(db, request.headers.get("x-rx-auth"))
        patient = None
    else:
        patient = await auth.patient_from_token(db, request.headers.get("authorization"))
    try:
        form = await request.form(max_files=1, max_fields=5)
    except Exception as exc:
        raise RxError(400, "Send the photo as a form upload") from exc
    photo = form.get("photo")
    if not isinstance(photo, UploadFile):
        raise RxError(400, "Choose a photo")
    if patient is not None:
        recent = await store.value(
            db,
            "SELECT count(*) FROM rx_prescriptions WHERE patient_id = :p AND uploaded_at > now() - interval '1 day'",
            {"p": patient.id},
        )
        if int(recent) >= cfg.uploads_per_day():
            await store.event(db, patient.label, "patient", patient.id, "upload_limit")
            await db.commit()
            raise RxError(429, "Too many photos today. Please try again tomorrow or talk to your ANM.")
        pid, via, by, actor = patient.id, "app", None, patient.label
    else:
        raw = form.get("patient_id")
        patient_id = int(raw) if isinstance(raw, str) and raw.isdigit() else None
        if patient_id is None or not await store.value(
            db, "SELECT 1 FROM rx_patients WHERE id = :id", {"id": patient_id}
        ):
            raise RxError(400, "Choose the patient")
        pid, via, by, actor = patient_id, "staff", staff.login, staff.label
    data = await photo.read(limit + 1)
    if len(data) > limit:
        raise too_large
    try:
        return await pipeline.upload(db, pid, data, via, by, actor)
    except ValueError as exc:
        raise RxError(400, "This is not a photo") from exc


@router.get("/rx/patient/prescriptions")
@answers
async def patient_prescriptions(
    request: Request, _patient: PatientAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """The signed-in patient's last 20 photos and their state (no prescription data)."""
    patient = await patient_signed_in(request, db)
    rows = await store.rows(
        db,
        "SELECT id, uploaded_at, status FROM rx_prescriptions WHERE patient_id = :p ORDER BY uploaded_at DESC LIMIT 20",
        {"p": patient.id},
    )
    return [{"id": r["id"], "uploaded_at": r["uploaded_at"], "state": PATIENT_STATUS[r["status"]]} for r in rows]


# ================================================================== review: prescriptions
async def _rx(db: AsyncSession, rx_id: int) -> dict[str, Any]:
    row = await store.one(
        db,
        f"SELECT {RX_COLS} FROM rx_prescriptions p JOIN rx_patients pt ON pt.id = p.patient_id WHERE p.id = :id",  # noqa: S608
        {"id": rx_id},
    )
    if not row:
        raise RxError(404, "Prescription not found")
    return row


async def _open(db: AsyncSession, rx_id: int) -> dict[str, Any]:
    rx = await _rx(db, rx_id)
    if rx["status"] not in OPEN:
        raise RxError(409, f"This prescription is already {rx['status'].replace('_', ' ')}")
    return rx


async def _lines(db: AsyncSession, rx_id: int) -> list[dict[str, Any]]:
    return await store.rows(
        db,
        f"SELECT {LINE_COLS} FROM rx_lines WHERE prescription_id = :rx ORDER BY n",  # noqa: S608 (fixed columns)
        {"rx": rx_id},
    )


async def _followups(db: AsyncSession, rx_id: int) -> list[dict[str, Any]]:
    return await store.rows(
        db,
        "SELECT id, kind, text, days, due_date, box FROM rx_followups WHERE prescription_id = :rx ORDER BY id",
        {"rx": rx_id},
    )


@router.get("/rx/admin/prescriptions")
@answers
async def staff_list(
    request: Request, status: str = Query(""), _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    await signed_in(request, db)
    wanted = [s for s in status.split(",") if s]
    return await store.rows(
        db,
        "SELECT p.id, p.patient_id, COALESCE(pt.code, '…' || right(pt.phone, 4)) AS patient_code,"
        " pt.name AS patient_name, p.uploaded_at, p.status,"
        " p.mask->>'decision' AS masking, p.decided_by, p.decided_at, count(l.id) AS lines,"
        " count(l.id) FILTER (WHERE l.confidence = 'flagged') AS flagged,"
        " count(l.id) FILTER (WHERE l.checked) AS checked, count(l.id) FILTER (WHERE l.score < 70) AS low,"
        " (SELECT count(*) FROM rx_masking_reports m WHERE m.prescription_id = p.id) AS masking_reports"
        " FROM rx_prescriptions p JOIN rx_patients pt ON pt.id = p.patient_id"
        " LEFT JOIN rx_lines l ON l.prescription_id = p.id"
        " WHERE (cardinality(CAST(:wanted AS TEXT[])) = 0 OR p.status = ANY(CAST(:wanted AS TEXT[])))"
        " GROUP BY p.id, pt.code, pt.name, pt.phone ORDER BY p.uploaded_at DESC LIMIT 200",
        {"wanted": wanted},
    )


@router.get("/rx/admin/prescriptions/{rx_id}")
@answers
async def staff_detail(
    rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    await signed_in(request, db)
    rx = await _rx(db, rx_id)
    current = await store.one(
        db,
        "SELECT id, decided_at FROM rx_prescriptions WHERE patient_id = :p AND active AND id <> :id",
        {"p": rx["patient_id"], "id": rx_id},
    )
    events = await store.rows(
        db,
        "SELECT at, actor, action, details FROM rx_events"
        " WHERE entity = 'prescription' AND entity_id = :id ORDER BY at",
        {"id": str(rx_id)},
    )
    reports = await store.rows(
        db,
        "SELECT reported_by AS by, at, note FROM rx_masking_reports WHERE prescription_id = :id ORDER BY at",
        {"id": rx_id},
    )
    return {
        **rx,
        "hidden": rx["hidden"] or [],
        "notes": notes_of(rx),
        "lines": await _lines(db, rx_id),
        "followups": await _followups(db, rx_id),
        "current_plan": {"id": current["id"], "verified_at": current["decided_at"]} if current else None,
        "masking_reports": reports,
        "events": events,
    }


@router.get("/rx/admin/prescriptions/{rx_id}/photo")
@answers
async def staff_photo(
    rx_id: int,
    request: Request,
    which: Literal["original", "masked"] = "original",
    _staff: StaffAuth = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    await signed_in(request, db)  # sign-in in a header only: a token in the URL ends up in access logs
    column = "original" if which == "original" else "masked"
    data = await store.value(db, f"SELECT {column} FROM rx_prescriptions WHERE id = :id", {"id": rx_id})  # noqa: S608
    if not data:
        raise RxError(404, "No photo")
    return Response(bytes(data), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/rx/admin/medicines")
@answers
async def medicine_names(
    request: Request, q: str = Query("", max_length=120), _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """Up to 3 close names from the official medicine lists, for the review screen's name buttons."""
    await signed_in(request, db)
    from . import catalogue

    c = catalogue.match(q, n=3)
    return {"found": c["found"], "names": c["candidates"]}


class LineEdit(BaseModel):
    kind: str | None = None
    name: str | None = Field(None, min_length=1, max_length=120)
    display_name: str | None = Field(None, max_length=120)
    strength: str | None = Field(None, max_length=60)
    slots: dict[str, float] | None = None
    dose_unit: str | None = Field(None, max_length=20)
    days: int | None = Field(None, ge=1, le=3650)
    clear_days: bool = False
    food: str | None = Field(None, max_length=30)
    checked: bool | None = None


EDITABLE = ("kind", "name", "display_name", "strength", "slots", "dose_unit", "days", "food", "checked")


@router.post("/rx/admin/prescriptions/{rx_id}/lines/{line_id}", openapi_extra=json_body(LineEdit))
@answers
async def edit_line(
    rx_id: int, line_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """Every change is recorded (who, when, before -> after)."""
    staff = await signed_in(request, db)
    b: LineEdit = await body(request, LineEdit)
    if b.kind is not None and b.kind not in KINDS:
        raise RxError(400, "Unknown reminder type")
    if b.slots is not None and any(k not in SLOTS or v < 0 for k, v in b.slots.items()):
        raise RxError(400, "Unknown time of day")
    await _open(db, rx_id)
    before = await store.one(
        db,
        f"SELECT {LINE_COLS} FROM rx_lines WHERE id = :id AND prescription_id = :rx",  # noqa: S608
        {"id": line_id, "rx": rx_id},
    )
    if not before:
        raise RxError(404, "Line not found")
    changes: dict[str, Any] = {k: getattr(b, k) for k in EDITABLE if getattr(b, k) is not None}
    if b.clear_days:
        changes["days"] = None
    if "slots" in changes:
        changes["slots"] = {k: (int(v) if float(v).is_integer() else v) for k, v in changes["slots"].items() if v}
    diff = {k: [before[k], v] for k, v in changes.items() if before[k] != v}
    if not diff:
        return {"ok": True, "changed": []}
    sets = ", ".join(f"{k} = CAST(:{k} AS JSONB)" if k == "slots" else f"{k} = :{k}" for k in diff)
    params: dict[str, Any] = {k: store.js(v[1]) if k == "slots" else v[1] for k, v in diff.items()}
    if "checked" in diff:
        sets += ", checked_by = :checked_by, checked_at = now()"
        params["checked_by"] = staff.label if b.checked else None
    params["line_id"] = line_id
    await store.run(db, f"UPDATE rx_lines SET {sets} WHERE id = :line_id", params)  # noqa: S608 (column names fixed)
    if "name" in diff:  # keep the AI's original the first time; back to it = not corrected
        ai_name = before["ai_name"] if before["ai_name"] is not None else before["name"]
        back = (b.name or "").strip() == (ai_name or "").strip()
        await store.run(
            db,
            "UPDATE rx_lines SET ai_name = :ai, name_corrected_by = :by,"
            " name_corrected_at = CASE WHEN :back THEN NULL ELSE now() END WHERE id = :id",
            {"ai": ai_name, "by": None if back else staff.label, "back": back, "id": line_id},
        )
    await store.event(db, staff.label, "prescription", rx_id, "line_edited", {"line": before["n"], "changes": diff})
    await db.commit()
    return {"ok": True, "changed": list(diff)}


class NewLine(BaseModel):
    written: str = Field(min_length=2, max_length=300)
    form: str = Field("tablet", max_length=30)


@router.post("/rx/admin/prescriptions/{rx_id}/lines", openapi_extra=json_body(NewLine))
@answers
async def new_line(rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    staff = await signed_in(request, db)
    b: NewLine = await body(request, NewLine)
    await _open(db, rx_id)
    line_id = await pipeline.add_line(db, rx_id, b.written.strip(), b.form, staff.label)
    await db.commit()
    return {"id": line_id}


class FollowupEdit(BaseModel):
    id: int | None = None  # None = a new follow-up typed by staff
    kind: Literal["visit", "test"] = "visit"
    text: str | None = Field(None, max_length=300)
    days: int | None = Field(None, ge=1, le=365)
    remove: bool = False


@router.post("/rx/admin/prescriptions/{rx_id}/followups", openapi_extra=json_body(FollowupEdit))
@answers
async def edit_followup(
    rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    staff = await signed_in(request, db)
    b: FollowupEdit = await body(request, FollowupEdit)
    await _open(db, rx_id)
    if b.id is None:
        fid = await store.value(
            db,
            "INSERT INTO rx_followups (prescription_id, kind, text, days) VALUES (:rx, :k, :t, :d) RETURNING id",
            {"rx": rx_id, "k": b.kind, "t": b.text or "Set by the ANM/MO", "d": b.days},
        )
        await store.event(db, staff.label, "prescription", rx_id, "followup_added", {"kind": b.kind, "days": b.days})
        await db.commit()
        return {"id": fid}
    if b.remove:
        await store.run(
            db, "DELETE FROM rx_followups WHERE id = :id AND prescription_id = :rx", {"id": b.id, "rx": rx_id}
        )
        await store.event(db, staff.label, "prescription", rx_id, "followup_removed", {"id": b.id})
    else:
        await store.run(
            db,
            "UPDATE rx_followups SET days = :d WHERE id = :id AND prescription_id = :rx",
            {"d": b.days, "id": b.id, "rx": rx_id},
        )
        await store.event(db, staff.label, "prescription", rx_id, "followup_set", {"id": b.id, "days": b.days})
    await db.commit()
    return {"ok": True}


class Decision(BaseModel):
    note: str = Field("", max_length=1000)
    condition: str | None = None
    referrals_told: bool = False  # the ANM ticked "Told the patient" for every referral on the card


NOTE_TYPES = ("referral", "test", "advice", "other")


def notes_of(rx: dict[str, Any]) -> list[dict[str, Any]]:
    """Everything else the reader found on the card (2026-12-28: only follow-ups were shown, so tests, advice and
    referrals such as "आज जिला अस्पताल जाएं" never reached the ANM). Text exactly as written, with its place on the
    original photo. Follow-ups are left out: they have their own cards (rx_followups)."""
    report = rx.get("mask") or {}
    out = []
    for o in (rx.get("reading") or {}).get("other") or []:
        text = str(o.get("text") or "").strip()
        if not text or o.get("type") == "follow_up":
            continue
        typ = o.get("type") if o.get("type") in NOTE_TYPES else "other"
        out.append({"type": typ, "text": text, "box": pipeline.photo_box(o.get("box_2d"), report)})
    return out


def guess_condition(diagnosis: str | None) -> str:
    """Pre-fill the condition from the diagnosis as read (staff can change it)."""
    t = (diagnosis or "").lower()
    htn = bool(re.search(r"\bhtn\b|hypertens|\bbp\b|high blood pressure", t))
    dm = bool(re.search(r"\bt2?\s?dm\b|\bdm\b|diabet|\bsugar\b", t))
    return "both" if htn and dm else "htn" if htn else "dm" if dm else "not_known"


async def _verify(
    db: AsyncSession, rx_id: int, staff: Staff, note: str, condition: str | None, referrals_told: bool = False
) -> dict[str, Any]:
    """Every line must be checked; a home medicine needs its times of day; a referral on the card must have been told
    to the patient; the newest approved prescription becomes the patient's plan. No duration on the card = reminders
    until the next prescription."""
    if condition not in CONDITIONS:
        raise RxError(400, "Confirm the condition (hypertension, diabetes, both, neither or not known)")
    rx = await _open(db, rx_id)
    referrals = [n["text"] for n in notes_of(rx) if n["type"] == "referral"]
    if referrals and not referrals_told:
        raise RxError(400, 'This card has a referral: tell the patient, then tick "Told the patient"')
    lines = await _lines(db, rx_id)
    if not lines:
        raise RxError(400, "No medicine lines")
    if any(not ln["checked"] for ln in lines):
        raise RxError(400, "Every line must be checked before approving")
    undecided = [ln["n"] for ln in lines if ln["kind"] == "anm_sets"]
    if undecided:
        raise RxError(400, f"Line {', '.join(map(str, undecided))}: decide the reminder (home medicine or none)")
    missing = [ln["n"] for ln in lines if ln["kind"] == "home" and not ln["slots"]]
    if missing:
        raise RxError(400, f"Line {', '.join(map(str, missing))}: choose how often (the card does not say)")
    today = datetime.now(IST).date()
    await store.run(
        db,
        "UPDATE rx_followups SET due_date = CAST(:today AS DATE) + days"
        " WHERE prescription_id = :rx AND days IS NOT NULL",
        {"today": today, "rx": rx_id},
    )
    newer = await store.value(  # a newer prescription of the same patient is already the plan
        db,
        "SELECT id FROM rx_prescriptions WHERE patient_id = :p AND active"
        " AND uploaded_at > (SELECT uploaded_at FROM rx_prescriptions WHERE id = :id)",
        {"p": rx["patient_id"], "id": rx_id},
    )
    activate = newer is None
    if activate:  # the latest prescription replaces the list (Dr. Garima's rule)
        await store.run(
            db, "UPDATE rx_prescriptions SET active = false WHERE patient_id = :p AND active", {"p": rx["patient_id"]}
        )
    await store.run(
        db,
        "UPDATE rx_prescriptions SET status = 'verified', decided_by = :by, decided_at = now(), decision_note = :note,"
        " condition = :c, active = :a WHERE id = :id",
        {"by": staff.label, "note": note, "c": condition, "a": activate, "id": rx_id},
    )
    await store.event(
        db,
        staff.label,
        "prescription",
        rx_id,
        "verified",
        {"condition": condition, "active": activate, "lines": len(lines), "referrals_told": len(referrals)},
    )
    await db.commit()
    return {
        "ok": True,
        "active": activate,
        "warning": None
        if activate
        else "A newer prescription is already the patient's plan; this one was not activated",
    }


@router.post("/rx/admin/prescriptions/{rx_id}/verify", openapi_extra=json_body(Decision))
@answers
async def verify(rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    staff = await signed_in(request, db)
    b: Decision = await body(request, Decision)
    return await _verify(db, rx_id, staff, b.note, b.condition, b.referrals_told)


@router.post("/rx/admin/prescriptions/{rx_id}/approve", openapi_extra=json_body(Decision))
@answers
async def approve(rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    """One click approves every line as shown (each recorded as checked by the reviewer) and the prescription. The
    condition defaults to the one guessed from the diagnosis."""
    staff = await signed_in(request, db)
    b: Decision = await body(request, Decision)
    rx = await _open(db, rx_id)
    n = await store.run(
        db,
        "UPDATE rx_lines SET checked = true, checked_by = :by, checked_at = now()"
        " WHERE prescription_id = :rx AND NOT checked",
        {"by": staff.label, "rx": rx_id},
    )
    await store.event(db, staff.label, "prescription", rx_id, "approved_all", {"lines": n})
    condition = b.condition or guess_condition((rx.get("reading") or {}).get("diagnosis"))
    return await _verify(db, rx_id, staff, b.note, condition, b.referrals_told)


async def _decide(db: AsyncSession, rx_id: int, staff: Staff, status: str, note: str) -> dict[str, Any]:
    await _open(db, rx_id)
    await store.run(
        db,
        "UPDATE rx_prescriptions SET status = :s, decided_by = :by, decided_at = now(), decision_note = :note"
        " WHERE id = :id",
        {"s": status, "by": staff.label, "note": note, "id": rx_id},
    )
    await store.event(db, staff.label, "prescription", rx_id, status, {"note": note[:200]})
    await db.commit()
    return {"ok": True}


@router.post("/rx/admin/prescriptions/{rx_id}/reject", openapi_extra=json_body(Decision))
@answers
async def reject(rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    staff = await signed_in(request, db)
    b: Decision = await body(request, Decision)
    return await _decide(db, rx_id, staff, "rejected", b.note)


@router.post("/rx/admin/prescriptions/{rx_id}/clearer-photo", openapi_extra=json_body(Decision))
@answers
async def clearer_photo(
    rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    staff = await signed_in(request, db)
    b: Decision = await body(request, Decision)
    return await _decide(db, rx_id, staff, "clearer_photo_requested", b.note)


class MaskReport(BaseModel):
    note: str = Field("", max_length=500)


@router.post("/rx/admin/prescriptions/{rx_id}/masking-problem", openapi_extra=json_body(MaskReport))
@answers
async def masking_problem(
    rx_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    staff = await signed_in(request, db)
    b: MaskReport = await body(request, MaskReport)
    await _rx(db, rx_id)
    await store.run(
        db,
        "INSERT INTO rx_masking_reports (prescription_id, reported_by, note) VALUES (:rx, :by, :note)",
        {"rx": rx_id, "by": staff.label, "note": b.note},
    )
    await store.event(db, staff.label, "prescription", rx_id, "masking_problem_reported")
    await db.commit()
    return {"ok": True}


# ================================================================== patients (staff view)
@router.get("/rx/admin/patients")
@answers
async def patients(request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    """Registered patients (they sign up in the app) with their number of photos."""
    await signed_in(request, db)
    return await store.rows(
        db,
        "SELECT pt.id, pt.name, pt.phone, pt.active, pt.locked_until, pt.last_login_at, pt.created_at,"
        " count(p.id) AS uploads, max(p.uploaded_at) AS last_upload"
        " FROM rx_patients pt LEFT JOIN rx_prescriptions p ON p.patient_id = pt.id"
        " GROUP BY pt.id ORDER BY pt.created_at DESC",
    )


@router.post("/rx/admin/patients/{patient_id}/reset-mpin")
@answers
async def reset_mpin(
    patient_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """A forgotten MPIN: a new random one, shown once to staff to give to the patient; signs the patient out."""
    staff = await signed_in(request, db)
    mpin = auth.random_mpin()
    n = await store.run(
        db,
        "UPDATE rx_patients SET mpin_hash = :h, token_version = token_version + 1, failed_logins = 0,"
        " locked_until = NULL WHERE id = :id AND phone IS NOT NULL",
        {"h": auth.hash_password(mpin), "id": patient_id},
    )
    if not n:
        raise RxError(404, "Patient not found")
    await store.event(db, staff.label, "patient", patient_id, "patient_mpin_reset")
    await db.commit()
    return {"mpin": mpin}


class PatientChange(BaseModel):
    active: bool


@router.post("/rx/admin/patients/{patient_id}", openapi_extra=json_body(PatientChange))
@answers
async def change_patient(
    patient_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """Turn a patient account off (signed out everywhere, cannot sign in) or on again."""
    staff = await signed_in(request, db)
    b: PatientChange = await body(request, PatientChange)
    n = await store.run(
        db,
        "UPDATE rx_patients SET active = :a, token_version = token_version + 1, failed_logins = 0, locked_until = NULL"
        " WHERE id = :id",
        {"a": b.active, "id": patient_id},
    )
    if not n:
        raise RxError(404, "Patient not found")
    await store.event(db, staff.label, "patient", patient_id, "patient_on" if b.active else "patient_off")
    await db.commit()
    return {"ok": True}


# ================================================================== staff accounts (admins)
@router.get("/rx/admin/staff")
@answers
async def staff_accounts(request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    staff = await signed_in(request, db)
    auth.require_admin(staff)
    return await store.rows(
        db,
        "SELECT id, login, name, role, active, locked_until, created_at, created_by FROM rx_staff ORDER BY created_at",
    )


class NewStaff(BaseModel):
    login: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=100)
    role: Literal["anm", "mo", "admin"]
    password: str | None = Field(None, max_length=200)


@router.post("/rx/admin/staff", openapi_extra=json_body(NewStaff))
@answers
async def add_staff(request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)) -> Any:
    """A new account. Without a password, a random one is made and shown once."""
    staff = await signed_in(request, db)
    auth.require_admin(staff)
    b: NewStaff = await body(request, NewStaff)
    login_name = b.login.lower()
    if await store.value(db, "SELECT 1 FROM rx_staff WHERE login = :l", {"l": login_name}):
        raise RxError(409, f"User name {login_name} is already used")
    password = b.password or auth.random_password()
    auth.check_new_password(password)
    sid = await store.value(
        db,
        "INSERT INTO rx_staff (login, name, role, password_hash, created_by) VALUES (:l, :n, :r, :h, :by) RETURNING id",
        {"l": login_name, "n": b.name.strip(), "r": b.role, "h": auth.hash_password(password), "by": staff.label},
    )
    await store.event(db, staff.label, "staff", sid, "staff_added", {"login": login_name, "role": b.role})
    await db.commit()
    return {"id": sid, "login": login_name, "password": None if b.password else password}


class StaffChange(BaseModel):
    active: bool | None = None
    role: Literal["anm", "mo", "admin"] | None = None
    reset_password: bool = False


@router.post("/rx/admin/staff/{staff_id}", openapi_extra=json_body(StaffChange))
@answers
async def change_staff(
    staff_id: int, request: Request, _staff: StaffAuth = None, db: AsyncSession = Depends(get_db)
) -> Any:
    """Turn an account on or off, change its role, or reset its password (a new random one, shown once). Turning it
    off or resetting the password signs the person out everywhere."""
    staff = await signed_in(request, db)
    auth.require_admin(staff)
    b: StaffChange = await body(request, StaffChange)
    target = await store.one(db, "SELECT id, login, role, active FROM rx_staff WHERE id = :id", {"id": staff_id})
    if not target:
        raise RxError(404, "Account not found")
    if staff_id == staff.id and (b.active is False or (b.role and b.role != "admin")):
        raise RxError(400, "You cannot turn off or demote your own account")
    out: dict[str, Any] = {"ok": True}
    if b.active is not None:
        await store.run(
            db,
            "UPDATE rx_staff SET active = :a, token_version = token_version + 1, failed_logins = 0, locked_until = NULL"
            " WHERE id = :id",
            {"a": b.active, "id": staff_id},
        )
    if b.role is not None:
        await store.run(db, "UPDATE rx_staff SET role = :r WHERE id = :id", {"r": b.role, "id": staff_id})
    if b.reset_password:
        password = auth.random_password()
        await store.run(
            db,
            "UPDATE rx_staff SET password_hash = :h, token_version = token_version + 1, failed_logins = 0,"
            " locked_until = NULL WHERE id = :id",
            {"h": auth.hash_password(password), "id": staff_id},
        )
        out["password"] = password
    await store.event(
        db,
        staff.label,
        "staff",
        staff_id,
        "staff_changed",
        {"active": b.active, "role": b.role, "password_reset": b.reset_password},
    )
    await db.commit()
    return out


@router.get("/rx/admin/events")
@answers
async def events(
    request: Request,
    limit: int = Query(200, ge=1, le=1000),
    _staff: StaffAuth = None,
    db: AsyncSession = Depends(get_db),
) -> Any:
    """The audit log (admins): sign-ins, uploads, edits, decisions, patient and staff account changes."""
    staff = await signed_in(request, db)
    auth.require_admin(staff)
    return await store.rows(
        db,
        "SELECT at, actor, entity, entity_id, action, details FROM rx_events ORDER BY id DESC LIMIT :n",
        {"n": limit},
    )
