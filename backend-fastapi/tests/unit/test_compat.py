"""New tests for the compatibility layers (config semantics, validation messages, JSON/dates, text helpers)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.errors import HttpError, bad_request, build_error_payload, unauthorized
from app.core.jsjson import js_iso, js_stringify
from app.core.validation import validate_body
from app.modules.auth.dto import MobileRotateDto, MobileSignupDto, UpdateMobileProfileDto
from app.modules.auth.service import clean_text, normalize_phone
from tests.conftest import make_settings


# ---- config: NestJS resolution semantics ----
def test_unset_fallback_flags_default_true_but_empty_string_is_false() -> None:
    assert make_settings().voice_stt_fallback_enabled is True
    assert make_settings(VOICE_STT_FALLBACK_ENABLED="").voice_stt_fallback_enabled is False


def test_boolean_flags_are_strings_not_coerced() -> None:
    assert make_settings(AI_PROVIDER_ENABLED="false").ai_provider_enabled is False
    assert make_settings(AI_PROVIDER_ENABLED="TRUE").ai_provider_enabled is True


def test_numeric_defaults_and_or_semantics() -> None:
    s = make_settings(MOBILE_AUTH_TOKEN_TTL_SECONDS="0", RATE_LIMIT_WINDOW_SECONDS="abc")
    assert s.mobile_auth_token_ttl_seconds == 900  # Number('0') || 900
    assert s.rate_limit_window_seconds == 60  # NaN || 60
    assert make_settings().knowledge_min_relevance_score == 0.7


def test_missing_required_env_fails_fast() -> None:
    from app.core.config import ConfigError, Settings

    with pytest.raises(ConfigError):
        Settings(env_file="/nonexistent", environ={})


# ---- validation: messages identical to recorded class-validator output ----
GOLDEN = Path("golden/patient_auth")


@pytest.mark.parametrize(
    ("golden_step", "dto"),
    [
        ("03-signup-invalid-pin", MobileSignupDto),
        ("04-signup-missing-fields", MobileSignupDto),
        ("05-signup-bad-gender", MobileSignupDto),
        ("12-profile-update-invalid", UpdateMobileProfileDto),
        ("17-refresh-malformed", MobileRotateDto),
    ],
)
def test_validation_messages_match_golden(golden_step: str, dto: object) -> None:
    rec = json.loads((GOLDEN / f"{golden_step}.json").read_text())
    with pytest.raises(HttpError) as err:
        validate_body(dto, rec["request"]["json"])  # type: ignore[arg-type]
    assert err.value.response == rec["response"]["body"]["error"]["detail"]


def test_whitelist_strips_unknown_and_transforms_age() -> None:
    body = {
        "fullName": "A B",
        "phone": "9800000001",
        "pin": "1234",
        "age": "45",
        "gender": "male",
        "state": "Haryana",
        "district": "Faridabad",
        "isAdmin": True,
    }
    clean = validate_body(MobileSignupDto, body)
    assert "isAdmin" not in clean and clean["age"] == 45


# ---- error envelope ----
def test_error_envelope_shapes() -> None:
    status, payload, _ = build_error_payload(unauthorized("Missing Authorization header"), "c1")
    assert status == 401 and payload["error"]["code"] == "TENANT_ACCESS_DENIED"
    assert payload["error"]["detail"] == {
        "message": "Missing Authorization header",
        "error": "Unauthorized",
        "statusCode": 401,
    }
    status, payload, _ = build_error_payload(HttpError("Too many failed attempts. Try again later.", 429), "c")
    assert payload["error"]["code"] == "TOO_MANY_REQUESTS" and payload["error"]["detail"] == {}
    status, payload, _ = build_error_payload(bad_request("SESSION_EXPIRED"), "c")
    assert status == 410 and payload["error"]["code"] == "SESSION_EXPIRED"
    status, payload, _ = build_error_payload(RuntimeError("boom"), "c")
    assert status == 500 and payload["error"]["retryable"] is True


# ---- JSON and dates ----
def test_js_iso_truncates_to_milliseconds() -> None:
    assert js_iso(datetime(2026, 12, 4, 10, 42, 38, 75999, tzinfo=UTC)) == "2026-12-04T10:42:38.075Z"


def test_js_stringify_numbers_and_unicode() -> None:
    assert js_stringify({"a": 1.0, "b": 0.5, "c": "हिंदी", "d": None}) == '{"a":1,"b":0.5,"c":"हिंदी","d":null}'


# ---- text helpers ----
def test_normalize_phone_rules() -> None:
    assert normalize_phone("+91 98000 00001") == "9800000001"
    assert normalize_phone("09800000001") == "9800000001"
    with pytest.raises(HttpError):
        normalize_phone("५८००००००००")  # Devanagari digits are not \d in JavaScript


def test_clean_text_collapses_js_whitespace() -> None:
    assert clean_text("  Ram  Kumar\x07 ") == "Ram Kumar"
