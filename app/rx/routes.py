"""Prescription API: the patient's side (/api/rx...) and the ANM/MO verification side (/admin/api/rx...)."""
import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .. import config, db
from ..auth import check_admin, check_patient_id
from . import service

router = APIRouter()
SLOTS = ("morning", "afternoon", "night", "any")
KINDS = ("home", "as_needed", "history", "clinic", "anm_sets", "crossed_out", "removed")
CONDITIONS = ("htn", "dm", "both", "neither", "not_known")
IST = timezone(timedelta(hours=5, minutes=30))
LINE_COLS = ("id", "n", "source", "written", "name", "suggested_name", "display_name", "form", "strength", "line_status",
             "kind", "slots", "dose_unit", "days", "food", "notes", "flags", "ai", "confidence", "checked", "checked_by",
             "checked_at", "ai_name", "name_corrected_by", "name_corrected_at", "score", "as_read")
RX_COLS = ("id", "patient_id", "uploaded_at", "status", "quality", "mask", "reading", "error", "condition", "decided_by",
           "decided_at", "decision_note", "active")


def _patient(pid: str) -> None:
    check_patient_id(pid)


def _staff(token: str | None) -> None:
    check_admin(token)


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _rx(conn, rx_id: int) -> dict:
    r = conn.execute(f"SELECT {', '.join(RX_COLS)} FROM prescriptions WHERE id = %s", (rx_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Prescription not found")
    return {k: _iso(v) for k, v in zip(RX_COLS, r)}


def _lines(conn, rx_id: int) -> list[dict]:
    rows = conn.execute(f"SELECT {', '.join(LINE_COLS)} FROM rx_lines WHERE prescription_id = %s ORDER BY n", (rx_id,))
    return [{k: _iso(v) for k, v in zip(LINE_COLS, r)} for r in rows.fetchall()]


def _followups(conn, rx_id: int) -> list[dict]:
    rows = conn.execute("SELECT id, kind, text, days, due_date, visited, box FROM rx_followups WHERE prescription_id = %s ORDER BY id",
                        (rx_id,)).fetchall()
    return [{"id": a, "kind": b, "text": c, "days": d, "due_date": _iso(e), "visited": f, "box": g}
            for a, b, c, d, e, f, g in rows]


# ================================================================== patient
@router.post("/api/rx")
async def patient_upload(patient_id: str = Form(...), photo: UploadFile = File(...)):
    _patient(patient_id)
    data = await photo.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(413, "Photo too large")
    try:
        return service.upload(patient_id, data)
    except ValueError:
        raise HTTPException(400, "Not a photo")


@router.get("/api/rx")
def patient_list(patient_id: str):
    _patient(patient_id)
    with db.connect() as conn:
        rows = conn.execute("""SELECT id, uploaded_at, status, decision_note, active FROM prescriptions
                                WHERE patient_id = %s ORDER BY uploaded_at DESC LIMIT 20""", (patient_id,)).fetchall()
    return [{"id": a, "uploaded_at": _iso(b), "status": c, "note": d if c in ("rejected", "clearer_photo_requested") else None,
             "active": e} for a, b, c, d, e in rows]


def _plan(conn, patient_id: str) -> dict | None:
    row = conn.execute("SELECT id, decided_at FROM prescriptions WHERE patient_id = %s AND active ORDER BY decided_at DESC LIMIT 1",
                       (patient_id,)).fetchone()
    if not row:
        return None
    rx_id, start = row
    start_day = start.astimezone(IST).date()
    meds, as_needed = [], []
    for ln in _lines(conn, rx_id):
        name = ln["display_name"] or ln["name"] or ln["written"]
        item = {"line_id": ln["id"], "name": name, "strength": ln["strength"], "written": ln["written"],
                "slots": {k: v for k, v in (ln["slots"] or {}).items() if v}, "dose_unit": ln["dose_unit"],
                "days": ln["days"], "food": ln["food"], "notes": ln["notes"]}
        if ln["days"]:
            item["until"] = (start_day + timedelta(days=ln["days"] - 1)).isoformat()
        if ln["kind"] == "home":
            meds.append(item)
        elif ln["kind"] == "as_needed":
            as_needed.append(item)
    fus = [f for f in _followups(conn, rx_id) if f["due_date"]]
    times = dict(conn.execute("SELECT slot, time FROM reminder_times WHERE patient_id = %s", (patient_id,)).fetchall())
    return {"prescription_id": rx_id, "verified_on": start_day.isoformat(), "medicines": meds, "as_needed": as_needed,
            "followups": fus, "times": times}


@router.get("/api/plan")
def patient_plan(patient_id: str):
    _patient(patient_id)
    with db.connect() as conn:
        return _plan(conn, patient_id) or {"medicines": [], "as_needed": [], "followups": [], "times": {}}


class Times(BaseModel):
    patient_id: str
    times: dict[str, str]


@router.post("/api/reminder-times")
def set_times(body: Times):
    _patient(body.patient_id)
    with db.connect() as conn:
        for slot, t in body.times.items():
            if slot not in SLOTS:
                raise HTTPException(400, "Unknown time of day")
            try:
                datetime.strptime(t, "%H:%M")
            except ValueError:
                raise HTTPException(400, "Time must be HH:MM")
            conn.execute("""INSERT INTO reminder_times (patient_id, slot, time) VALUES (%s, %s, %s)
                            ON CONFLICT (patient_id, slot) DO UPDATE SET time = EXCLUDED.time""", (body.patient_id, slot, t))
    return {"ok": True}


@router.get("/api/today")
def today(patient_id: str):
    """Today's reminders: one per time of day with the medicines due, each with the patient's answer, and visit and
    test reminders (2 days before, on the day, and "Did you go?" from the day after)."""
    _patient(patient_id)
    now = datetime.now(IST)
    day = now.date()
    with db.connect() as conn:
        plan = _plan(conn, patient_id)
        if not plan:
            return {"doses": [], "visits": [], "needs_times": False}
        answers = {(l, s): (r, c, a) for l, s, r, c, a in conn.execute(
            "SELECT line_id, slot, response, later_count, at FROM doses WHERE patient_id = %s AND day = %s",
            (patient_id, day)).fetchall()}
    doses, needs = [], False
    for m in plan["medicines"]:
        if m.get("until") and day > date.fromisoformat(m["until"]):
            continue
        if "once a week" in (m.get("notes") or []) and (day - date.fromisoformat(plan["verified_on"])).days % 7:
            continue                                  # weekly medicine: the same weekday as the first day
        for slot, amount in m["slots"].items():
            t = plan["times"].get(slot)
            if not t:
                needs = True
                continue
            resp = answers.get((m["line_id"], slot))
            due = datetime.combine(day, datetime.strptime(t, "%H:%M").time(), IST)
            if resp and resp[0] in ("later", "not_taken"):
                due = max(due, resp[2].astimezone(IST)) + timedelta(hours=1)   # up to 3 more, 1 hour apart
            doses.append({"line_id": m["line_id"], "name": m["name"], "strength": m["strength"], "slot": slot,
                          "amount": amount, "unit": m["dose_unit"], "food": m["food"], "time": t,
                          "response": resp[0] if resp else None, "later_count": resp[1] if resp else 0,
                          "due_now": now >= due and (not resp or (resp[0] != "taken" and resp[1] < 3))})
    visits = []
    for f in plan["followups"]:
        due = date.fromisoformat(f["due_date"])
        if f["visited"] is None and due - timedelta(days=2) <= day:
            visits.append({**f, "ask_if_done": f["kind"] == "visit" and day > due})
    order = {s: i for i, s in enumerate(SLOTS)}
    doses.sort(key=lambda d: (d["time"], order[d["slot"]]))
    return {"doses": doses, "visits": visits, "needs_times": needs}


class Dose(BaseModel):
    patient_id: str
    line_id: int
    slot: Literal["morning", "afternoon", "night", "any"]
    response: Literal["taken", "not_taken", "later"]


@router.post("/api/dose")
def dose(body: Dose):
    _patient(body.patient_id)
    day = datetime.now(IST).date()
    with db.connect() as conn:
        ok = conn.execute("""SELECT 1 FROM rx_lines l JOIN prescriptions p ON p.id = l.prescription_id
                              WHERE l.id = %s AND p.patient_id = %s AND p.active""", (body.line_id, body.patient_id)).fetchone()
        if not ok:
            raise HTTPException(404, "Not in your current plan")
        conn.execute("""INSERT INTO doses (patient_id, line_id, day, slot, response, later_count) VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (line_id, day, slot) DO UPDATE SET response = EXCLUDED.response, at = now(),
                          later_count = doses.later_count + CASE WHEN EXCLUDED.response = 'taken' THEN 0 ELSE 1 END""",
                     (body.patient_id, body.line_id, day, body.slot, body.response, 0 if body.response == "taken" else 1))
    return {"ok": True}


class Visited(BaseModel):
    patient_id: str
    followup_id: int
    visited: bool


@router.post("/api/visit")
def visit(body: Visited):
    _patient(body.patient_id)
    with db.connect() as conn:
        n = conn.execute("""UPDATE rx_followups f SET visited = %s FROM prescriptions p
                             WHERE f.id = %s AND p.id = f.prescription_id AND p.patient_id = %s""",
                         (body.visited, body.followup_id, body.patient_id)).rowcount
        if not n:
            raise HTTPException(404, "Not found")
        db.event(conn, "patient", "followup", body.followup_id, "visited" if body.visited else "not_visited")
    return {"ok": True}


# ================================================================== ANM / MO
@router.get("/admin/api/rx")
def staff_list(status: str = Query(""), x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT p.id, p.patient_id, p.uploaded_at, p.status, p.mask->>'decision', p.decided_by, p.decided_at,
                      count(l.id), count(l.id) FILTER (WHERE l.confidence = 'flagged'), count(l.id) FILTER (WHERE l.checked),
                      count(l.id) FILTER (WHERE l.score < 70),
                      (SELECT count(*) FROM masking_reports m WHERE m.prescription_id = p.id)
                 FROM prescriptions p LEFT JOIN rx_lines l ON l.prescription_id = p.id
                WHERE (%s = '' OR p.status = ANY(%s)) GROUP BY p.id ORDER BY p.uploaded_at DESC LIMIT 200""",
            (status, [s for s in status.split(",") if s])).fetchall()   # several statuses: "a,b,c"
    keys = ("id", "patient_id", "uploaded_at", "status", "masking", "decided_by", "decided_at", "lines", "flagged",
            "checked", "low", "masking_reports")
    return [{k: _iso(v) for k, v in zip(keys, r)} for r in rows]


@router.get("/admin/api/rx/{rx_id}")
def staff_detail(rx_id: int, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        rx = _rx(conn, rx_id)
        active = conn.execute("""SELECT id, decided_at FROM prescriptions WHERE patient_id = %s AND active AND id <> %s""",
                              (rx["patient_id"], rx_id)).fetchone()
        events = conn.execute("""SELECT at, actor, action, details FROM events WHERE entity = 'prescription' AND entity_id = %s
                                  ORDER BY at""", (str(rx_id),)).fetchall()
        reports = conn.execute("SELECT reported_by, at, note FROM masking_reports WHERE prescription_id = %s ORDER BY at",
                               (rx_id,)).fetchall()
        return {**rx, "lines": _lines(conn, rx_id), "followups": _followups(conn, rx_id),
                "current_plan": {"id": active[0], "verified_at": _iso(active[1])} if active else None,
                "has_masked": (service.folder(rx_id) / "masked.jpg").exists(),
                "hidden": service.hidden_areas(rx_id),
                "masking_reports": [{"by": a, "at": _iso(b), "note": c} for a, b, c in reports],
                "events": [{"at": _iso(a), "actor": b, "action": c, "details": d} for a, b, c, d in events]}


@router.get("/admin/api/medicines")
def staff_medicine_names(q: str = Query("", max_length=120), x_admin_token: str | None = Header(None)):
    """Up to 3 close names from the official medicine lists, for the review screen's name buttons (2026-12-24)."""
    _staff(x_admin_token)
    from . import catalogue
    c = catalogue.match(q, n=3)
    return {"found": c["found"], "names": c["candidates"]}


@router.get("/admin/api/rx/{rx_id}/photo")
def staff_photo(rx_id: int, which: Literal["original", "masked"] = "original", x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)     # header only: a token in the URL ends up in access logs (it did, 2026-12-21)
    f = service.folder(rx_id) / f"{which}.jpg"
    if not f.exists():
        raise HTTPException(404, "No photo")
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class LineEdit(BaseModel):
    by: str = Field(min_length=1)
    kind: str | None = None
    name: str | None = Field(None, min_length=1, max_length=120)   # correct the AI's reading of the name
    display_name: str | None = None
    strength: str | None = None
    slots: dict[str, float] | None = None
    dose_unit: str | None = None
    days: int | None = Field(None, ge=1, le=3650)
    clear_days: bool = False
    food: str | None = None
    checked: bool | None = None


EDITABLE = ("kind", "name", "display_name", "strength", "slots", "dose_unit", "days", "food", "checked")


def _open(conn, rx_id: int) -> dict:
    rx = _rx(conn, rx_id)
    if rx["status"] not in ("awaiting_verification", "not_sent"):
        raise HTTPException(409, f"Prescription is {rx['status']}")
    return rx


@router.post("/admin/api/rx/{rx_id}/lines/{line_id}")
def edit_line(rx_id: int, line_id: int, body: LineEdit, x_admin_token: str | None = Header(None)):
    """Every change is recorded (who, when, before -> after)."""
    _staff(x_admin_token)
    if body.kind is not None and body.kind not in KINDS:
        raise HTTPException(400, "Unknown kind")
    if body.slots is not None and any(k not in SLOTS or v < 0 for k, v in body.slots.items()):
        raise HTTPException(400, "Bad times of day")
    with db.connect() as conn:
        _open(conn, rx_id)
        cur = conn.execute(f"SELECT {', '.join(LINE_COLS)} FROM rx_lines WHERE id = %s AND prescription_id = %s",
                           (line_id, rx_id)).fetchone()
        if not cur:
            raise HTTPException(404, "Line not found")
        before = dict(zip(LINE_COLS, cur))
        changes = {k: getattr(body, k) for k in EDITABLE if getattr(body, k) is not None}
        if body.clear_days:
            changes["days"] = None
        if "slots" in changes:
            changes["slots"] = {k: (int(v) if float(v).is_integer() else v) for k, v in changes["slots"].items() if v}
        diff = {k: [before[k], v] for k, v in changes.items() if before[k] != v}
        if not diff:
            return {"ok": True, "changed": []}
        sets = ", ".join(f"{k} = %s" for k in diff)
        vals = [Jsonb(v[1]) if k == "slots" else v[1] for k, v in diff.items()]
        if "checked" in diff:
            sets += ", checked_by = %s, checked_at = now()"
            vals.append(body.by if body.checked else None)
        conn.execute(f"UPDATE rx_lines SET {sets} WHERE id = %s", (*vals, line_id))
        if "name" in diff:                    # keep the AI's original the first time; back to it = not corrected
            ai_name = before["ai_name"] if before["ai_name"] is not None else before["name"]
            back = (body.name or "").strip() == (ai_name or "").strip()
            conn.execute("""UPDATE rx_lines SET ai_name = %s, name_corrected_by = %s,
                                   name_corrected_at = CASE WHEN %s THEN NULL ELSE now() END WHERE id = %s""",
                         (ai_name, None if back else body.by, back, line_id))
        db.event(conn, body.by, "prescription", rx_id, "line_edited",
                 {"line": before["n"], "changes": {k: v for k, v in diff.items()}})
    return {"ok": True, "changed": list(diff)}


class NewLine(BaseModel):
    by: str = Field(min_length=1)
    written: str = Field(min_length=2, max_length=300)
    form: str = "tablet"


@router.post("/admin/api/rx/{rx_id}/lines")
def new_line(rx_id: int, body: NewLine, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        _open(conn, rx_id)
        return {"id": service.add_line(conn, rx_id, body.written.strip(), body.form, body.by)}


class FollowupEdit(BaseModel):
    by: str = Field(min_length=1)
    id: int | None = None                 # None = a new follow-up typed by the ANM/MO
    kind: Literal["visit", "test"] = "visit"
    text: str | None = None
    days: int | None = Field(None, ge=1, le=365)
    remove: bool = False


@router.post("/admin/api/rx/{rx_id}/followups")
def edit_followup(rx_id: int, body: FollowupEdit, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        _open(conn, rx_id)
        if body.id is None:
            fid = conn.execute("INSERT INTO rx_followups (prescription_id, kind, text, days) VALUES (%s,%s,%s,%s) RETURNING id",
                               (rx_id, body.kind, body.text or "Set by the ANM/MO", body.days)).fetchone()[0]
            db.event(conn, body.by, "prescription", rx_id, "followup_added", {"kind": body.kind, "days": body.days})
            return {"id": fid}
        if body.remove:
            conn.execute("DELETE FROM rx_followups WHERE id = %s AND prescription_id = %s", (body.id, rx_id))
            db.event(conn, body.by, "prescription", rx_id, "followup_removed", {"id": body.id})
        else:
            conn.execute("UPDATE rx_followups SET days = %s WHERE id = %s AND prescription_id = %s", (body.days, body.id, rx_id))
            db.event(conn, body.by, "prescription", rx_id, "followup_set", {"id": body.id, "days": body.days})
    return {"ok": True}


class Decision(BaseModel):
    by: str = Field(min_length=1)
    note: str = ""
    condition: str | None = None


@router.post("/admin/api/rx/{rx_id}/verify")
def verify(rx_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    """Every line must be checked; a home medicine needs its times of day; the newest verified prescription becomes the
    plan. No duration on the card = reminders until the next prescription (quick review, 2026-12-21: the reviewer is
    not asked for what the card does not say; needs Dr. Garima's sign-off, it replaces "the ANM/MO sets it")."""
    _staff(x_admin_token)
    if body.condition not in CONDITIONS:
        raise HTTPException(400, "Confirm the condition (HTN, diabetes, both, neither or not known)")
    with db.connect() as conn:
        rx = _open(conn, rx_id)
        lines = _lines(conn, rx_id)
        if not lines:
            raise HTTPException(400, "No medicine lines")
        if any(not l["checked"] for l in lines):
            raise HTTPException(400, "Every line must be checked before verifying")
        undecided = [l["n"] for l in lines if l["kind"] == "anm_sets"]
        if undecided:
            raise HTTPException(400, f"Lines {undecided}: decide the reminders (home medicine with times, or no reminder)")
        missing = [l["n"] for l in lines if l["kind"] == "home" and not l["slots"]]
        if missing:
            raise HTTPException(400, f"Lines {missing}: choose how often (the card does not say)")
        today = datetime.now(IST).date()
        conn.execute("UPDATE rx_followups SET due_date = %s::date + days WHERE prescription_id = %s AND days IS NOT NULL",
                     (today, rx_id))
        newer = conn.execute("""SELECT id FROM prescriptions WHERE patient_id = %s AND active AND uploaded_at > %s""",
                             (rx["patient_id"], rx["uploaded_at"])).fetchone()
        activate = newer is None
        if activate:   # the latest prescription replaces the list (Dr. Garima's rule)
            conn.execute("UPDATE prescriptions SET active = false WHERE patient_id = %s AND active", (rx["patient_id"],))
        conn.execute("""UPDATE prescriptions SET status = 'verified', decided_by = %s, decided_at = now(), decision_note = %s,
                         condition = %s, active = %s WHERE id = %s""", (body.by, body.note, body.condition, activate, rx_id))
        db.event(conn, body.by, "prescription", rx_id, "verified",
                 {"condition": body.condition, "active": activate, "lines": len(lines)})
    return {"ok": True, "active": activate,
            "warning": None if activate else "A newer prescription is already the patient's plan; this one was not activated"}


def guess_condition(diagnosis: str | None) -> str:
    """Pre-fill the condition from the diagnosis as read (the reviewer can change it)."""
    t = (diagnosis or "").lower()
    htn = bool(re.search(r"\bhtn\b|hypertens|\bbp\b|high blood pressure", t))
    dm = bool(re.search(r"\bt2?\s?dm\b|\bdm\b|diabet|\bsugar\b", t))
    return "both" if htn and dm else "htn" if htn else "dm" if dm else "not_known"


@router.post("/admin/api/rx/{rx_id}/approve")
def approve(rx_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    """Quick review (2026-12-21): one click approves every line as shown (each recorded as checked by the reviewer)
    and verifies the prescription. The condition defaults to the one guessed from the diagnosis."""
    _staff(x_admin_token)
    with db.connect() as conn:
        rx = _open(conn, rx_id)
        n = conn.execute("""UPDATE rx_lines SET checked = true, checked_by = %s, checked_at = now()
                             WHERE prescription_id = %s AND NOT checked""", (body.by, rx_id)).rowcount
        db.event(conn, body.by, "prescription", rx_id, "approved_all", {"lines": n})
        cond = body.condition or guess_condition((rx.get("reading") or {}).get("diagnosis"))
    return verify(rx_id, Decision(by=body.by, note=body.note, condition=cond), x_admin_token)


@router.post("/admin/api/rx/{rx_id}/reject")
def reject(rx_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        _open(conn, rx_id)
        conn.execute("""UPDATE prescriptions SET status = 'rejected', decided_by = %s, decided_at = now(), decision_note = %s
                         WHERE id = %s""", (body.by, body.note, rx_id))
        db.event(conn, body.by, "prescription", rx_id, "rejected", {"note": body.note[:200]})
    return {"ok": True}


@router.post("/admin/api/rx/{rx_id}/clearer-photo")
def clearer_photo(rx_id: int, body: Decision, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        _open(conn, rx_id)
        conn.execute("""UPDATE prescriptions SET status = 'clearer_photo_requested', decided_by = %s, decided_at = now(),
                         decision_note = %s WHERE id = %s""", (body.by, body.note, rx_id))
        db.event(conn, body.by, "prescription", rx_id, "clearer_photo_requested", {"note": body.note[:200]})
    return {"ok": True}


class MaskReport(BaseModel):
    by: str = Field(min_length=1)
    note: str = Field("", max_length=500)


@router.post("/admin/api/rx/{rx_id}/masking-problem")
def masking_problem(rx_id: int, body: MaskReport, x_admin_token: str | None = Header(None)):
    _staff(x_admin_token)
    with db.connect() as conn:
        _rx(conn, rx_id)
        conn.execute("INSERT INTO masking_reports (prescription_id, reported_by, note) VALUES (%s, %s, %s)",
                     (rx_id, body.by, body.note))
        db.event(conn, body.by, "prescription", rx_id, "masking_problem_reported")
    return {"ok": True}
