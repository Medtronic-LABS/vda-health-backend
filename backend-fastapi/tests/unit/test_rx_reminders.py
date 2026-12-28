"""Prescription module reminders (app/modules/rx/reminders.py, fcm.py): what is due when, with a fixed clock. No
database, network or Firebase."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.core.config import reset_settings
from app.modules.rx import fcm, reminders
from app.modules.rx import settings as cfg
from app.modules.rx.reminders import IST
from tests.conftest import make_settings

START = date(2027, 1, 16)


def now_at(day: date, hhmm: str) -> datetime:
    return reminders.at(day, hhmm)


def plan(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "prescription_id": 9,
        "verified_on": START.isoformat(),
        "verified_at": now_at(START, "07:00").isoformat(),
        "medicines": [
            {
                "line_id": 1,
                "name": "Metformin",
                "strength": "500mg",
                "slots": {"morning": 1, "night": 1},
                "dose_unit": "tablet",
                "food": "after",
                "notes": [],
                "until": None,
            },
            {
                "line_id": 2,
                "name": "Amlodipine",
                "strength": "5mg",
                "slots": {"morning": 1},
                "dose_unit": "tablet",
                "food": None,
                "notes": [],
                "until": (START + timedelta(days=4)).isoformat(),
            },
        ],
        "followups": [],
    }
    base.update(extra)
    return base


def keys(due: list[reminders.Due]) -> list[str]:
    return [d.key for d in due]


def test_first_dose_reminder_at_the_default_time() -> None:
    assert reminders.due_notifications(now_at(START, "07:59"), 5, plan(), {}, set()) == []
    due = reminders.due_notifications(now_at(START, "08:00"), 5, plan(), {}, set())
    assert keys(due) == ["dose:5:2027-01-16:morning:1"]
    d = due[0]
    assert d.text_key == "dose_morning" and d.data == {"day": "2027-01-16", "slot": "morning", "attempt": "1"}
    assert (d.ttl, d.channel, d.tag) == (3600, "medicine_reminders", "dose-2027-01-16-morning")


def test_patient_time_replaces_the_default() -> None:
    chosen = {"morning": "07:30"}
    assert reminders.due_notifications(now_at(START, "07:29"), 5, plan(verified_at=None), chosen, set()) == []
    assert keys(reminders.due_notifications(now_at(START, "07:30"), 5, plan(verified_at=None), chosen, set())) == [
        "dose:5:2027-01-16:morning:1"
    ]
    due = reminders.due_notifications(now_at(START, "21:05"), 5, plan(), {"morning": "07:30", "night": "21:00"}, set())
    assert keys(due) == ["dose:5:2027-01-16:night:1"]


def test_re_reminders_one_hour_apart_up_to_three_more() -> None:
    for hhmm, attempt in (("09:00", 2), ("10:30", 3), ("11:59", 4)):
        due = reminders.due_notifications(now_at(START, hhmm), 5, plan(), {}, set())
        assert keys(due) == [f"dose:5:2027-01-16:morning:{attempt}"]
        assert due[0].text_key == "dose_again"
    assert reminders.due_notifications(now_at(START, "12:00"), 5, plan(), {}, set()) == []  # no fifth


def test_stops_when_every_medicine_of_that_time_is_taken() -> None:
    one = {(1, "2027-01-16", "morning")}
    both = one | {(2, "2027-01-16", "morning")}
    assert keys(reminders.due_notifications(now_at(START, "09:00"), 5, plan(), {}, one)) == [
        "dose:5:2027-01-16:morning:2"
    ]
    assert reminders.due_notifications(now_at(START, "09:00"), 5, plan(), {}, both) == []


def test_approved_after_the_time_still_reminded_within_the_hour() -> None:
    late = plan(verified_at=now_at(START, "08:30").isoformat())
    due = reminders.due_notifications(now_at(START, "08:31"), 5, late, {}, set())
    assert keys(due) == ["dose:5:2027-01-16:morning:1"] and due[0].text_key == "dose_morning"
    later = plan(verified_at=now_at(START, "09:30").isoformat())
    due = reminders.due_notifications(now_at(START, "09:31"), 5, later, {}, set())
    assert keys(due) == ["dose:5:2027-01-16:morning:2"] and due[0].text_key == "dose_morning"  # the first one it gets
    due = reminders.due_notifications(now_at(START, "10:00"), 5, later, {}, set())
    assert due[0].text_key == "dose_again"


def test_until_and_once_a_week() -> None:
    after = START + timedelta(days=5)
    meds = reminders.medicines_on(plan()["medicines"], after, START)  # type: ignore[arg-type]
    assert [m["line_id"] for m in meds] == [1]  # amlodipine stopped after 5 days
    weekly = [{"line_id": 3, "slots": {"any": 1}, "notes": ["once a week"], "until": None}]
    days = [d for d in range(15) if reminders.slots_on(weekly, START + timedelta(days=d), START)]
    assert days == [0, 7, 14]


def test_visit_and_test_reminders() -> None:
    fus = [
        {"id": 77, "kind": "visit", "text": "Review after 1 month", "due_date": "2027-02-15", "visited": None},
        {"id": 78, "kind": "test", "text": "with reports", "due_date": "2027-02-10", "visited": None},
    ]
    p = plan(medicines=[], followups=fus)
    on = lambda d, t="08:00": keys(reminders.due_notifications(now_at(d, t), 5, p, {}, set()))  # noqa: E731
    assert on(date(2027, 2, 13), "07:59") == []
    assert on(date(2027, 2, 13)) == ["visit:77:before"]
    assert on(date(2027, 2, 15)) == ["visit:77:today"]
    assert on(date(2027, 2, 8)) == ["test:78:before"]
    assert on(date(2027, 2, 10)) == ["test:78:today"]
    assert on(date(2027, 2, 16)) == ["visit_check:77:2027-02-16"]
    assert on(date(2027, 2, 18)) == ["visit_check:77:2027-02-18"]
    assert on(date(2027, 2, 19)) == []  # three days at most
    fus[0]["visited"] = False
    assert on(date(2027, 2, 17)) == []  # answered: no more


def test_status_notification() -> None:
    d = reminders.status_notification(5, 12, "clearer_photo_requested")
    assert d is not None and d.text_key == "rx_clearer" and d.ttl == 24 * 3600 and d.channel == "updates"
    assert d.data == {"prescription_id": "12", "status": "clearer_photo_requested"}
    assert reminders.status_notification(5, 12, "awaiting_verification") is None


def test_texts_are_generic_and_in_both_languages() -> None:
    for key, both in reminders.TEXTS.items():
        assert set(both) == {"en", "hi"}, key
        assert not any(w in both["en"].lower() for w in ("metformin", "diabet", "hypert")), key
    assert reminders.text("dose_morning", "en")[1] == "Time for your morning medicines"
    assert reminders.text("dose_morning", "xx")[1] == "सुबह की दवा लेने का समय"  # Hindi unless English asked


def test_today_view() -> None:
    answers = {(1, "morning"): {"response": "taken", "later_count": 0}}
    view = reminders.today_view(now_at(START, "08:30"), plan(), {"morning": "08:00"}, answers)
    assert [(d["line_id"], d["slot"], d["response"], d["due_now"]) for d in view["doses"]] == [
        (1, "morning", "taken", False),
        (2, "morning", None, True),
        (1, "night", None, False),
    ]
    assert view["needs_times"] is True  # night is still on the default time
    empty = reminders.today_view(now_at(START, "08:30"), {"medicines": [], "followups": []}, {}, {})
    assert empty["doses"] == [] and empty["needs_times"] is False


def test_valid_time() -> None:
    assert reminders.valid_time("07:30") and not reminders.valid_time("7:30") and not reminders.valid_time("25:00")


@pytest.mark.parametrize(
    ("env", "want"),
    [
        ({}, False),
        ({"RX_FCM_PROJECT_ID": "p"}, False),
        ({"RX_FCM_PROJECT_ID": "p", "RX_FCM_CREDENTIALS": "/nope"}, False),
    ],
)
def test_firebase_off_until_configured(env: dict[str, str], want: bool) -> None:
    reset_settings(make_settings(**env))
    assert fcm.configured() is want


def test_firebase_on_with_a_credentials_file(tmp_path: object) -> None:
    path = tmp_path / "sa.json"  # type: ignore[operator]
    path.write_text("{}")
    reset_settings(make_settings(FIREBASE_PROJECT_ID="p", GOOGLE_APPLICATION_CREDENTIALS=str(path)))
    assert fcm.configured() and cfg.fcm_project_id() == "p"
    reset_settings(make_settings(RX_REMINDERS="false"))
    assert cfg.reminders_on() is False


def test_clock_is_india_time() -> None:
    assert now_at(START, "08:00").utcoffset() == timedelta(hours=5, minutes=30)
    assert IST.utcoffset(None) == timedelta(hours=5, minutes=30)
