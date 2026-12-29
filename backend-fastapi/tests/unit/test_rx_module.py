"""Prescription module (app/modules/rx): rules, confidence, line building, photo geometry, sign-in helpers and the
on/off switch. No database, network, AI or real photos (synthetic images only)."""

from __future__ import annotations

import time

import cv2
import jwt
import numpy as np
import pytest
from fastapi.responses import FileResponse, JSONResponse

from app.core.config import reset_settings
from app.modules.rx import auth, catalogue, pipeline, read, router, rules
from app.modules.rx import settings as cfg
from app.modules.rx.privacy import photo
from tests.conftest import make_settings

SECRET = "x" * 40


def use(**env: str) -> None:
    reset_settings(make_settings(**env))


# ------------------------------------------------------------------ rules agreed with Dr. Garima
@pytest.mark.parametrize(
    ("written", "form", "want"),
    [
        (
            "T. Metformin 500mg BD x 1 month",
            "tablet",
            {"kind": "home", "slots": {"morning": 1, "night": 1}, "days": 30},
        ),
        ("T. PCM 500mg SOS", "tablet", {"kind": "as_needed", "slots": {}}),
        ("Inj Diclofenac 75mg IM stat", "injection", {"kind": "clinic", "slots": {}}),
        ("Syp Bevon 5ml OD x 1 month", "syrup", {"kind": "home", "slots": {"any": 5}, "days": 30, "dose_unit": "ml"}),
        ("T. Amlodipine 5mg ODHS x 1 month", "tablet", {"kind": "home", "slots": {"night": 1}, "days": 30}),
        (
            "T. Glimepiride 1mg 1-0-1 x 15 days",
            "tablet",
            {"kind": "home", "slots": {"morning": 1, "night": 1}, "days": 15},
        ),
        ("[struck: T. Atenolol 50mg OD]", "tablet", {"kind": "crossed_out", "shown": False}),
    ],
)
def test_rules_give_the_agreed_schedule(written: str, form: str, want: dict[str, object]) -> None:
    got = rules.rules(written, form)
    for key, value in want.items():
        assert got.get(key) == value, f"{written!r}: {key} = {got.get(key)!r}, expected {value!r}"


@pytest.mark.parametrize(
    ("written", "form", "fields", "want"),
    [  # synthetic cards (2026-12-28)
        (
            "Syp Ambroxol 5ml _ 5 days\n1 x 1 x 1",
            "syrup",
            {"amount": "5 ml", "pattern": "1-1-1"},
            {"slots": {"morning": 5, "afternoon": 5, "night": 5}, "days": 5},
        ),
        (
            "Inj Insulin NPH 10 Unit S/C - HS x 30 day",
            "injection",
            {"amount": "10 Unit", "pattern": "0-0-1"},
            {"kind": "home", "slots": {"night": 10}, "dose_unit": "unit", "days": 30},
        ),
        (
            "T. Chlorthalidone 25mg 1/2 OD",
            "tablet",
            {"amount": "1/2", "duration": "30 days"},
            {"slots": {"any": 0.5}, "days": 30},
        ),
        (
            "T. metformin 500mg x TDS दिन में 3 बार खाने के साथ x 30 dy",
            "tablet",
            {"food": "after"},
            {"food": "with", "days": 30},
        ),
        ("T. Metformin 500mg with meals BD x 30 days", "tablet", None, {"food": "with"}),
        ("T. Aspirin 75mg OD Aft food.", "tablet", None, {"food": "after"}),
        ("T. Metformin 500mg BD 1-0-1 x 30", "tablet", None, {"days": 30, "slots": {"morning": 1, "night": 1}}),
    ],
)
def test_rules_for_other_formats(
    written: str, form: str, fields: dict[str, str] | None, want: dict[str, object]
) -> None:
    got = rules.rules(written, form, fields)
    for key, value in want.items():
        assert got.get(key) == value, f"{written!r}: {key} = {got.get(key)!r}, expected {value!r}"


def test_notes_besides_medicines_are_kept_with_their_place() -> None:
    rx = {
        "mask": {"crop_top": 0.25},
        "reading": {
            "other": [
                {"type": "referral", "text": "आज जिला अस्पताल जाएं", "box_2d": [700, 300, 800, 900]},
                {"type": "test", "text": "HbA1c"},
                {"type": "follow_up", "text": "F/U 1 month"},
                {"type": "something", "text": "Bring old card"},
                {"type": "advice", "text": "  "},
            ]
        },
    }
    notes = router.notes_of(rx)
    assert [(n["type"], n["text"]) for n in notes] == [
        ("referral", "आज जिला अस्पताल जाएं"),
        ("test", "HbA1c"),
        ("other", "Bring old card"),
    ]
    assert notes[0]["box"] == [0.775, 0.3, 0.85, 0.9]
    assert notes[1]["box"] is None


def test_follow_up_days() -> None:
    assert rules.follow_up("Review after 1 month with reports") == 30
    assert rules.follow_up("Follow up after 2 weeks") == 14


# ------------------------------------------------------------------ confidence of a name
@pytest.mark.parametrize(
    ("check", "found", "unclear", "score"),
    [
        ({"name": True}, True, [], 95),
        ({"name": True}, False, [], 91),
        ({"name": False}, True, [], 60),
        ({"name": True}, True, ["name"], 60),
        (None, True, [], 75),
    ],
)
def test_confidence_table(check: dict[str, bool] | None, found: bool, unclear: list[str], score: int) -> None:
    assert read.confidence({"check": check, "catalogue": {"found": found}, "unclear": unclear}) == score


def test_medicine_list_finds_short_forms_and_suggests_close_names() -> None:
    assert catalogue.match("Tab. Amlo 5")["found"] is True
    assert catalogue.match("Metformin")["found"] is True
    assert "pantoprazole" in [c.lower() for c in catalogue.match("Pantoprazol")["candidates"]]


# ------------------------------------------------------------------ lines and geometry
def test_build_line_flags_disagreement_with_the_ai() -> None:
    agreed = pipeline.build_line(
        "T. Amlodipine 5mg OD x 30d", "tablet", "new", ai={"kind": "home", "slots": {"any": 1}}
    )
    assert agreed["kind"] == "home"
    history = pipeline.build_line("on T. Amlo 5mg", "tablet", "already_on", ai={})
    assert history["kind"] == "history"
    missing = pipeline.build_line("T. Amlodipine 5mg OD", "tablet", "new", ai=None)
    assert "AI cross-check not available" in missing["flags"]
    assert missing["confidence"] == "flagged"


def test_photo_box_maps_the_masked_copy_onto_the_original() -> None:
    assert pipeline.photo_box([100, 200, 300, 400], {}) == [0.1, 0.2, 0.3, 0.4]
    # a copy cropped below Rx starts 40% down the original
    assert pipeline.photo_box([0, 0, 500, 1000], {"crop_top": 0.4}) == [0.4, 0.0, 0.7, 1.0]
    assert pipeline.photo_box([300, 0, 100, 10], {}) is None
    assert pipeline.photo_box("nonsense", {}) is None


def _jpeg(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    assert ok
    return buf.tobytes()


def test_hidden_areas_finds_blacked_out_fields_and_a_cut_off_top() -> None:
    original = np.full((1000, 800, 3), 235, np.uint8)
    masked = original.copy()
    masked[100:160, 300:700] = 0  # a blacked-out field
    areas = pipeline.hidden_areas(_jpeg(original), _jpeg(masked))
    assert len(areas) == 1
    y0, x0, y1, x1 = areas[0]
    assert abs(y0 - 0.1) < 0.02 and abs(x0 - 0.375) < 0.02 and abs(y1 - 0.16) < 0.02 and abs(x1 - 0.875) < 0.02
    cropped = original[400:].copy()  # everything above 40% cut off
    assert pipeline.hidden_areas(_jpeg(original), _jpeg(cropped))[0] == [0.0, 0.0, 0.4, 1.0]


def test_quality_check_turns_back_a_small_photo() -> None:
    small = np.full((300, 400, 3), 200, np.uint8)
    q = photo.quality(small)
    assert q["ok"] is False and q["problems"]


# ------------------------------------------------------------------ sign-in helpers
def test_passwords_are_hashed_and_checked() -> None:
    hashed = auth.hash_password("correct horse battery")
    assert hashed != "correct horse battery"
    assert auth.password_ok("correct horse battery", hashed)
    assert not auth.password_ok("wrong", hashed)
    with pytest.raises(auth.RxError):
        auth.check_new_password("short")
    assert len(auth.random_password()) >= auth.MIN_PASSWORD


def test_tokens_need_a_long_secret_and_expire() -> None:
    staff = auth.Staff(id=7, login="sunita", name="Sunita", role="hcp")
    use(RX_AUTH_SECRET="too-short")
    with pytest.raises(auth.RxError) as err:
        auth.issue_token(staff, 1)
    assert err.value.status == 503
    use(RX_AUTH_SECRET=SECRET)
    claims = jwt.decode(auth.issue_token(staff, 3), SECRET, algorithms=["HS256"])
    assert claims["sub"] == "7" and claims["ver"] == 3 and claims["typ"] == auth.TOKEN_TYPE
    assert claims["exp"] - claims["iat"] == auth.TOKEN_HOURS * 3600
    assert claims["exp"] > time.time()


async def test_an_expired_or_foreign_token_is_refused() -> None:
    use(RX_AUTH_SECRET=SECRET)
    old = jwt.encode({"typ": auth.TOKEN_TYPE, "sub": "1", "ver": 1, "exp": int(time.time()) - 10}, SECRET, "HS256")
    other = jwt.encode({"typ": "mobile", "sub": "1", "exp": int(time.time()) + 60}, SECRET, "HS256")
    for token in (old, other, "garbage", None):
        with pytest.raises(auth.RxError) as err:
            await auth.staff_from_token(None, token)  # type: ignore[arg-type]  # refused before any database access
        assert err.value.status == 401


@pytest.mark.parametrize("mpin", ["1111", "1234", "4321", "123456", "654321", "000000", "12a4", "123", "12345"])
def test_weak_or_malformed_mpins_are_refused(mpin: str) -> None:
    with pytest.raises(auth.RxError):
        auth.check_mpin(mpin)


@pytest.mark.parametrize("mpin", ["2580", "9071", "385920"])
def test_good_mpins_are_accepted_and_only_hashed(mpin: str) -> None:
    auth.check_mpin(mpin)
    hashed = auth.hash_password(mpin)
    assert mpin not in hashed and auth.password_ok(mpin, hashed) and not auth.password_ok("0000", hashed)


def test_random_mpins_pass_the_check() -> None:
    for _ in range(50):
        auth.check_mpin(auth.random_mpin())


@pytest.mark.parametrize(
    ("raw", "want"), [("9876543210", "9876543210"), ("+91 98765 43210", "9876543210"), ("919876543210", "9876543210")]
)
def test_mobile_numbers_are_normalised(raw: str, want: str) -> None:
    assert auth.normalise_phone(raw) == want


@pytest.mark.parametrize("raw", ["12345", "1234567890", "98765432101", ""])
def test_bad_mobile_numbers_are_refused(raw: str) -> None:
    with pytest.raises(auth.RxError):
        auth.normalise_phone(raw)


async def test_patient_tokens_are_separate_from_staff_tokens() -> None:
    use(RX_AUTH_SECRET=SECRET)
    staff_token = auth.issue_token(auth.Staff(id=1, login="a", name="A", role="hcp"), 1)
    patient_token = auth.issue_patient_token(auth.Patient(id=1, name="P", phone="9876543210"), 1)
    claims = jwt.decode(patient_token, SECRET, algorithms=["HS256"])
    assert claims["typ"] == auth.PATIENT_TOKEN_TYPE and claims["exp"] - claims["iat"] == auth.PATIENT_TOKEN_DAYS * 86400
    for bad in (f"Bearer {staff_token}", None, "Bearer", "Bearer garbage"):  # refused before any database access
        with pytest.raises(auth.RxError) as err:
            await auth.patient_from_token(None, bad)  # type: ignore[arg-type]
        assert err.value.status == 401
    with pytest.raises(auth.RxError):
        await auth.staff_from_token(None, patient_token)  # type: ignore[arg-type]


def test_login_attempts_per_address_are_limited() -> None:
    auth._ip_attempts.clear()
    assert all(auth._ip_allowed("10.0.0.9") for _ in range(100))  # successful sign-ins do not count
    for _ in range(auth.IP_ATTEMPTS):
        auth._ip_failed("10.0.0.9")
    assert not auth._ip_allowed("10.0.0.9")
    assert auth._ip_allowed("10.0.0.10")


# ------------------------------------------------------------------ settings and the on/off switch
def test_settings_defaults() -> None:
    use()
    assert cfg.enabled() is False
    assert cfg.read_model() == "gemini-3.6-flash" and cfg.read_thinking() == "high"
    assert cfg.uploads_per_day() == 5 and cfg.max_upload_mb() == 15
    use(RX_ENABLED="true", RX_UPLOADS_PER_DAY="8", RX_MAX_UPLOAD_MB="nonsense")
    assert cfg.enabled() is True and cfg.uploads_per_day() == 8 and cfg.max_upload_mb() == 15


async def test_module_answers_404_while_off() -> None:
    use()
    off = await router.review_page()
    assert isinstance(off, JSONResponse) and off.status_code == 404
    use(RX_ENABLED="true")
    assert isinstance(await router.review_page(), FileResponse)


def test_condition_guessed_from_the_diagnosis() -> None:
    assert router.guess_condition("K/c/o T2DM x 8 years, HTN") == "both"
    assert router.guess_condition("Hypertension") == "htn"
    assert router.guess_condition("DM-II") == "dm"
    assert router.guess_condition("Cough x 3 days") == "not_known"
    assert router.guess_condition(None) == "not_known"


# ------------------------------------------------------------------ separate roles (2026-12-28)
@pytest.mark.parametrize(
    ("role", "reviews", "admins"), [("hcp", True, False), ("admin", False, True), ("anm", False, False)]
)
def test_admins_and_reviewers_are_separate(role: str, reviews: bool, admins: bool) -> None:
    staff = auth.Staff(id=1, login="x", name="X", role=role)
    for check, allowed in ((auth.require_reviewer, reviews), (auth.require_admin, admins)):
        if allowed:
            check(staff)
        else:
            with pytest.raises(auth.RxError) as err:
                check(staff)
            assert err.value.status == 403


# ------------------------------------------------------------------ profile and one sign-in (2026-12-28)
def test_profile_fields_checked() -> None:
    from app.modules.rx import profile

    use()
    ok = profile.clean({"age": "52", "gender": "Female", "district": " Faridabad ", "abha_number": "12 3456 7890 1234"})
    assert ok == {
        "age": 52,
        "gender": "female",
        "district": "Faridabad",
        "state": "Haryana",
        "language": "hi",
        "abha_number": "12-3456-7890-1234",
    }
    for bad in (
        {"age": 0},
        {"age": "x"},
        {"gender": "f"},
        {"district": ""},
        {"language": "fr"},
        {"abha_number": "123"},
    ):
        with pytest.raises(auth.RxError):
            profile.clean({"age": 40, "gender": "male", "district": "Palwal", **bad})
    assert profile.clean({"language": "en"}, partial=True) == {"language": "en"}
    assert profile.abha("") is None


def test_rx_patient_token_goes_to_the_rx_check() -> None:
    from app.core.security import identity

    use(RX_AUTH_SECRET=SECRET)
    token = auth.issue_patient_token(auth.Patient(id=3, name="A", phone="9876543210"), 1)
    assert identity._token_type(token) == "rx-patient"
    assert identity._token_type("a.b.c") is None


# ------------------------------------------------------------------ the patient's own details in the privacy gateway
def test_known_details_from_profile() -> None:
    k = pipeline.known_from("Lakshmi  Devi", "9876543210", "12-3456-7890-1234")
    assert k == ("Lakshmi Devi", "Lakshmi", "9876543210", "12345678901234")  # "Devi" alone is too common
    assert pipeline.known_from(None, None, None) == ()


def _box(x: float, y: float, w: float = 300, h: float = 30) -> np.ndarray:
    return np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], dtype=float)


def test_patient_details_left_on_masked_copy() -> None:
    known = pipeline.known_from("Lakshmi Devi", "9876543210", None)
    assert photo._patient_left([(_box(10, 10), "Laksmi D")], known)  # OCR slip, no label next to it
    assert photo._patient_left([(_box(10, 50), "ph 98765 43210")], known)
    assert not photo._patient_left([(_box(10, 90), "Tab Metformin 500 mg BD")], known)
    assert not photo._patient_left([(_box(10, 10), "Lakshmi")], ())  # no profile: nothing to match


def test_crop_with_patient_name_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        photo, "_ocr", lambda img, kind="en": [(_box(10, 10), "Tab Amlodipine 5mg OD"), (_box(10, 60), "Lakshmi")]
    )
    crop = np.zeros((200, 400, 3), dtype=np.uint8)
    assert photo._check_crop(crop, ("Lakshmi Devi", "Lakshmi")) == ["patient_details_left"]
    assert photo._check_crop(crop) == []


# ------------------------------------------------------------------ layout-free masking rules (default since 2026-12-29)
def test_medicine_and_doctor_lines_are_not_patient_identity() -> None:
    from app.modules.rx.privacy import body

    assert not body._identity_line("Tab Amlodipine 5mg OD x 1 month", ())
    assert not body._identity_line("Dr. Rahul MBBS (Intern)", ())
    assert body._identity_line("Name: S/o", ())
    assert body._identity_line("Tab Amlo 5mg ph 9876543210", ())  # a mobile number is identity wherever it is
    assert body._identity_line("Tab Amlodipine 5mg Lakshmi", ("Lakshmi Devi", "Lakshmi"))  # the patient's own name too


def test_only_identity_words_are_blacked_out() -> None:
    from app.modules.rx.privacy import body

    ln = {
        "h": 30.0,
        "items": [
            {"box": _box(10, 100, 200), "text": "S/o Ramesh", "x0": 10.0},
            {"box": _box(400, 100, 300), "text": "Tab Metformin 500mg BD", "x0": 400.0},
        ],
        "text": "S/o Ramesh Tab Metformin 500mg BD",
    }
    spans = body._spans(ln, width=1000)
    assert spans == [(0, 240)]  # a medicine line: only the identity words (padded by a line height)
    plain = {
        "h": 30.0,
        "items": [
            {"box": _box(100, 100, 150), "text": "Address", "x0": 100.0},
            {"box": _box(300, 100, 200), "text": "Ward 4", "x0": 300.0},
        ],
        "text": "Address Ward 4",
    }
    assert body._spans(plain, width=1000) == [(70, 1000)]  # no medicine: from the label to the right edge


def test_a_bar_to_the_right_edge_stops_before_a_medicine() -> None:
    from app.modules.rx.privacy import body

    out = np.full((300, 1000, 3), 255, dtype=np.uint8)
    name = {
        "h": 30.0,
        "top": 100.0,
        "bot": 130.0,
        "text": "Address Ward 4",
        "items": [{"box": _box(10, 100, 150), "text": "Address Ward 4", "x0": 10.0}],
    }
    med = {
        "h": 30.0,
        "top": 120.0,
        "bot": 150.0,
        "text": "Tab Atorvastatin 10mg OD",
        "items": [{"box": _box(400, 120, 300), "text": "Tab Atorvastatin 10mg OD", "x0": 400.0}],
    }
    body._black_line(out, name, 0, (), False, [med])
    assert (out[115, 0:300] == 0).all()  # the identity text is blacked out
    assert (out[135, 400:700] == 255).all()  # the medicine on the same rows stays readable


def test_medicine_hidden_is_measured_on_pixels() -> None:
    from app.modules.rx.privacy import body

    ln = {"top": 10.0, "bot": 39.0, "items": [{"box": _box(0, 10, 100)}]}
    blacked = np.zeros((100, 200), dtype=bool)
    assert body._hidden_share(ln, blacked) == 0.0
    blacked[10:40, 0:50] = True
    assert body._hidden_share(ln, blacked) > body.COVERED  # half of the line blacked out: hidden
    assert body._medicine_line({"text": "Tab Metformin 500 mg BD"})
    assert not body._medicine_line({"text": "Helpline 1060, www.orbo.org, ORGAN DONATION 10 ml"})
    assert not body._medicine_line({"text": "Dr Rahul (Intern) Tab"})


def test_top_area_ends_at_the_header_group() -> None:
    from app.modules.rx.privacy import body

    lines = [{"top": 100.0, "bot": 130.0}, {"top": 135.0, "bot": 165.0}, {"top": 600.0, "bot": 630.0}]
    assert body._header_group(lines, 30.0)["bot"] == 165.0  # the lone line far below does not count
