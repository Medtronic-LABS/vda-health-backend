"""What is due when: the patient's medicines for a day and the notifications the server sends (pure functions, no
database, so they can be tested with a fixed clock). All times are India time (IST).

Rules (handover brief for the app, 2026-12-23, sections 5-7; texts are DRAFTS needing Dr. Garima's sign-off):
* DOSE: one notification per time of day with medicines due, at the patient's time (else the default). Up to 3 more,
  1 hour apart, until every medicine of that time is answered "taken". A reminder more than an hour late is skipped;
  a prescription approved after a reminder's time still gets it within that hour (worded as the first reminder).
* VISIT: 2 days before the visit date and on the day, at the morning time. VISIT_CHECK: "Did you go?" the 3 days after,
  at the morning time, until the patient answers. TEST: 2 days before the test date and on it.
* RX_STATUS: at once when staff approve (and the prescription becomes the plan), reject or ask for a clearer photo.
* Weekly medicines on the same weekday as the first day; medicines stop after `until` (no duration = until the next
  approved prescription); as-needed medicines and lines given at the clinic get no reminder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ("morning", "afternoon", "night", "any")
DEFAULT_TIMES = {"morning": "08:00", "afternoon": "14:00", "night": "21:00", "any": "09:00"}  # PROPOSED, to confirm
DOSE_ATTEMPTS = 4  # the first reminder and up to 3 more (client questionnaire #13)
VISIT_CHECKS = 3
HOUR = timedelta(hours=1)

# Notification texts. DRAFT (brief table 7.4): need Dr. Garima's sign-off; Hindi and English must say the same thing.
# No medicine names, diagnosis or patient name: they show on the lock screen.
TITLE = {"hi": "सेहत साथी", "en": "Sehat Saathi"}
TEXTS: dict[str, dict[str, str]] = {
    "dose_morning": {"en": "Time for your morning medicines", "hi": "सुबह की दवा लेने का समय"},
    "dose_afternoon": {"en": "Time for your afternoon medicines", "hi": "दोपहर की दवा लेने का समय"},
    "dose_night": {"en": "Time for your night medicines", "hi": "रात की दवा लेने का समय"},
    "dose_any": {"en": "Time for today's medicines", "hi": "आज की दवा लेने का समय"},
    "dose_again": {"en": "Reminder: have you taken your medicines?", "hi": "याद दिलाना: क्या आपने दवा ले ली?"},
    "visit_before": {"en": "Doctor visit in 2 days", "hi": "2 दिन बाद डॉक्टर को दिखाने जाना है"},
    "visit_today": {"en": "Doctor visit today", "hi": "आज डॉक्टर को दिखाने जाना है"},
    "visit_check": {"en": "Did you go for your doctor visit?", "hi": "क्या आप डॉक्टर को दिखाने गए?"},
    "test_before": {
        "en": "Get your tests done in 2 days, before your doctor visit",
        "hi": "डॉक्टर को दिखाने से पहले 2 दिन में अपनी जाँच करवा लें",
    },
    "test_today": {"en": "Get your tests done today", "hi": "आज अपनी जाँच करवा लें"},
    "rx_verified": {"en": "Your medicine reminders have started", "hi": "आपकी दवा के रिमाइंडर शुरू हो गए हैं"},
    "rx_clearer": {
        "en": "Please take a clearer photo of your card",
        "hi": "कृपया अपने कार्ड की साफ़ फ़ोटो फिर से भेजें",
    },
    "rx_rejected": {
        "en": "Your prescription could not be used. Please contact your ANM.",
        "hi": "आपका पर्चा इस्तेमाल नहीं हो सका। कृपया अपनी एएनएम से संपर्क करें।",
    },
}
STATUS_TEXT = {"verified": "rx_verified", "clearer_photo_requested": "rx_clearer", "rejected": "rx_rejected"}
CHANNEL = {"DOSE": "medicine_reminders", "VISIT": "visits", "VISIT_CHECK": "visits", "TEST": "visits"}
TTL = {"DOSE": 3600, "VISIT": 12 * 3600, "VISIT_CHECK": 12 * 3600, "TEST": 12 * 3600, "RX_STATUS": 24 * 3600}


def text(key: str, language: str) -> tuple[str, str]:
    """(title, body) in the phone's language (Hindi unless the phone asked for English)."""
    lang = "en" if language == "en" else "hi"
    return TITLE[lang], TEXTS[key][lang]


@dataclass(frozen=True)
class Due:
    """One notification to send: `key` makes it unique (sent once, whatever happens)."""

    type: str
    key: str
    text_key: str
    data: dict[str, str] = field(default_factory=dict)

    @property
    def ttl(self) -> int:
        return TTL[self.type]

    @property
    def channel(self) -> str:
        return CHANNEL.get(self.type, "updates")

    @property
    def tag(self) -> str:
        """A newer notification with the same tag replaces the older one in the tray (no pile-up)."""
        if self.type == "DOSE":
            return f"dose-{self.data['day']}-{self.data['slot']}"
        if self.type == "RX_STATUS":
            return f"rx-{self.data['prescription_id']}"
        return f"{self.type.lower()}-{self.data.get('followup_id', '')}"


def clock(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


def valid_time(value: Any) -> bool:
    try:
        clock(str(value))
    except ValueError:
        return False
    return len(str(value)) == 5


def effective_times(chosen: dict[str, str]) -> dict[str, str]:
    """The patient's times, with the defaults for the times of day they never chose."""
    return {s: chosen.get(s) or DEFAULT_TIMES[s] for s in SLOTS}


def at(day: date, hhmm: str) -> datetime:
    return datetime.combine(day, clock(hhmm), IST)


def medicines_on(medicines: list[dict[str, Any]], day: date, start: date) -> list[dict[str, Any]]:
    """The home medicines due on `day` (plan started on `start`)."""
    out = []
    for m in medicines:
        if day < start:
            continue
        if m.get("until") and day > date.fromisoformat(m["until"]):
            continue
        if "once a week" in (m.get("notes") or []) and (day - start).days % 7:
            continue  # weekly medicine: the same weekday as the first day
        out.append(m)
    return out


def slots_on(medicines: list[dict[str, Any]], day: date, start: date) -> dict[str, list[int]]:
    """Time of day -> line ids due then."""
    out: dict[str, list[int]] = {}
    for m in medicines_on(medicines, day, start):
        for slot, amount in (m.get("slots") or {}).items():
            if amount and slot in SLOTS:
                out.setdefault(slot, []).append(int(m["line_id"]))
    return out


def plan_item(line: dict[str, Any], start: date) -> dict[str, Any]:
    """One line of the prescription as the app shows it."""
    return {
        "line_id": line["id"],
        "name": line.get("display_name") or line.get("name") or line.get("written"),
        "strength": line.get("strength"),
        "written": line.get("written"),
        "slots": {k: v for k, v in (line.get("slots") or {}).items() if v},
        "dose_unit": line.get("dose_unit"),
        "days": line.get("days"),
        "until": (start + timedelta(days=line["days"] - 1)).isoformat() if line.get("days") else None,
        "food": line.get("food"),
        "notes": line.get("notes") or [],
    }


def today_view(
    now: datetime,
    plan: dict[str, Any],
    chosen: dict[str, str],
    answers: dict[tuple[int, str], dict[str, Any]],
) -> dict[str, Any]:
    """The Today screen: each medicine due today per time of day with the patient's answer, and visit / test cards
    (from 2 days before; "Did you go?" after the date until answered)."""
    if not plan.get("prescription_id"):
        return {"day": now.date().isoformat(), "doses": [], "visits": [], "needs_times": False}
    day = now.date()
    start = date.fromisoformat(plan["verified_on"])
    times = effective_times(chosen)
    doses, used = [], set()
    for m in medicines_on(plan["medicines"], day, start):
        for slot, amount in m["slots"].items():
            used.add(slot)
            a = answers.get((m["line_id"], slot)) or {}
            due = at(day, times[slot])
            response, later = a.get("response"), int(a.get("later_count") or 0)
            doses.append(
                {
                    "line_id": m["line_id"],
                    "name": m["name"],
                    "strength": m["strength"],
                    "slot": slot,
                    "amount": amount,
                    "unit": m["dose_unit"],
                    "food": m["food"],
                    "time": times[slot],
                    "response": response,
                    "later_count": later,
                    "due_now": now >= due and response != "taken" and later < DOSE_ATTEMPTS - 1,
                }
            )
    order = {s: i for i, s in enumerate(SLOTS)}
    doses.sort(key=lambda d: (d["time"], order[d["slot"]]))
    visits = []
    for f in plan["followups"]:
        if not f.get("due_date") or f.get("visited") is not None:
            continue
        due_day = date.fromisoformat(f["due_date"])
        if due_day - timedelta(days=2) <= day:
            visits.append({**f, "ask_if_done": f["kind"] == "visit" and day > due_day})
    return {
        "day": day.isoformat(),
        "doses": doses,
        "visits": visits,
        "needs_times": any(s not in chosen for s in used),  # still on a default time: ask the patient once
    }


def due_notifications(
    now: datetime,
    patient_id: int,
    plan: dict[str, Any],
    chosen: dict[str, str],
    taken: set[tuple[int, str, str]],
) -> list[Due]:
    """Every reminder that should have gone out by `now` for this patient (the caller skips those already sent,
    by `key`). `taken` holds (line_id, day ISO, slot) answered "taken"."""
    if not plan.get("prescription_id"):
        return []
    start = date.fromisoformat(plan["verified_on"])
    plan_from = datetime.fromisoformat(plan["verified_at"]) if plan.get("verified_at") else at(start, "00:00")
    times = effective_times(chosen)
    day = now.date()
    out: list[Due] = []
    for slot, line_ids in slots_on(plan["medicines"], day, start).items():
        if all((lid, day.isoformat(), slot) in taken for lid in line_ids):
            continue
        first = at(day, times[slot])
        for attempt in range(1, DOSE_ATTEMPTS + 1):
            when = first + (attempt - 1) * HOUR
            if not when <= now < when + HOUR:
                continue  # not yet, or more than an hour late (skipped, not sent late)
            opening = attempt == 1 or when <= plan_from  # approved within this hour: the patient's first reminder
            out.append(
                Due(
                    "DOSE",
                    f"dose:{patient_id}:{day.isoformat()}:{slot}:{attempt}",
                    f"dose_{slot}" if opening else "dose_again",
                    {"day": day.isoformat(), "slot": slot, "attempt": str(attempt)},
                )
            )
    morning = at(day, times["morning"])
    if now < morning:
        return out
    for f in plan["followups"]:
        if not f.get("due_date") or f.get("visited") is not None:
            continue
        due_day = date.fromisoformat(f["due_date"])
        fid = str(f["id"])
        kind = "TEST" if f["kind"] == "test" else "VISIT"
        for stage, offset in (("before", 2), ("today", 0)):
            if day == due_day - timedelta(days=offset):
                out.append(
                    Due(
                        kind,
                        f"{kind.lower()}:{fid}:{stage}",
                        f"{kind.lower()}_{stage}",
                        {"followup_id": fid, "stage": stage},
                    )
                )
        if kind == "VISIT" and 1 <= (day - due_day).days <= VISIT_CHECKS:
            out.append(Due("VISIT_CHECK", f"visit_check:{fid}:{day.isoformat()}", "visit_check", {"followup_id": fid}))
    return out


def status_notification(patient_id: int, rx_id: int, status: str) -> Due | None:
    """The patient is told at once when staff decide (no notification while the photo is still being processed).
    A prescription is decided once, so the key is unique."""
    if status not in STATUS_TEXT:
        return None
    return Due(
        "RX_STATUS",
        f"rx_status:{patient_id}:{rx_id}:{status}",
        STATUS_TEXT[status],
        {"prescription_id": str(rx_id), "status": status},
    )
