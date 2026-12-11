"""Group 6: src/pii/pii-protection.service.spec.ts (DevelopmentPiiProtectionService), ported case by case against
app.modules.safety.pii.sanitize_text (synchronous in Python; the TS method is async only by signature)."""

from __future__ import annotations

import re

from app.modules.safety.pii import sanitize_text

# ── Edge cases ──


def test_should_handle_empty_string_input() -> None:
    result = sanitize_text("")
    assert result.sanitized_text == ""
    assert result.pii_detected is False
    assert result.detected_pii_categories == []
    assert result.status == "SUCCESS"


def test_should_handle_text_with_no_pii() -> None:
    result = sanitize_text("What is my blood sugar level?")
    assert result.pii_detected is False
    assert result.sanitized_text == "What is my blood sugar level?"


# ── ABHA Number ──


def test_should_detect_and_redact_abha_number() -> None:
    result = sanitize_text("My ABHA number is 91-1234-5678-9012")
    assert result.pii_detected is True
    assert "abha_number" in result.detected_pii_categories
    assert "[ABHA_NUMBER_REDACTED]" in result.sanitized_text
    assert "91-1234-5678-9012" not in result.sanitized_text


# ── ABHA Address ──


def test_should_detect_and_redact_abha_address_sbx() -> None:
    result = sanitize_text("My ABHA address is user123@sbx")
    assert result.pii_detected is True
    assert "abha_address" in result.detected_pii_categories
    assert "[ABHA_ADDRESS_REDACTED]" in result.sanitized_text


def test_should_detect_abha_address_abdm() -> None:
    result = sanitize_text("Contact me at test.user@abdm")
    assert result.pii_detected is True
    assert "abha_address" in result.detected_pii_categories


# ── Aadhaar ──


def test_should_detect_12_digit_aadhaar_with_spaces() -> None:
    result = sanitize_text("My Aadhaar is 1234 5678 9012")
    assert result.pii_detected is True
    assert "aadhaar" in result.detected_pii_categories
    assert "[AADHAAR_REDACTED]" in result.sanitized_text
    assert "1234 5678 9012" not in result.sanitized_text


def test_should_detect_12_digit_aadhaar_without_spaces() -> None:
    result = sanitize_text("Aadhaar: 123456789012")
    assert result.pii_detected is True
    assert "aadhaar" in result.detected_pii_categories


# ── PAN ──


def test_should_detect_pan_card_number() -> None:
    result = sanitize_text("My PAN is ABCDE1234F")
    assert result.pii_detected is True
    assert "pan" in result.detected_pii_categories
    assert "[PAN_REDACTED]" in result.sanitized_text
    assert "ABCDE1234F" not in result.sanitized_text


def test_should_detect_lowercase_pan() -> None:
    result = sanitize_text("PAN: abcde1234f")
    assert result.pii_detected is True
    assert "pan" in result.detected_pii_categories


# ── Phone ──


def test_should_detect_indian_mobile_number_10_digits() -> None:
    result = sanitize_text("Call me at 9876543210")
    assert result.pii_detected is True
    assert "phone" in result.detected_pii_categories
    assert "[PHONE_REDACTED]" in result.sanitized_text


def test_should_detect_number_with_plus91_prefix() -> None:
    result = sanitize_text("My number is +91 9876543210")
    assert result.pii_detected is True
    assert "phone" in result.detected_pii_categories


def test_should_detect_number_with_plus91_dash_prefix() -> None:
    result = sanitize_text("Contact: +91-8765432109")
    assert result.pii_detected is True
    assert "phone" in result.detected_pii_categories


def test_should_not_flag_numbers_starting_with_0_5() -> None:
    result = sanitize_text("Reference number 1234567890")
    # Indian mobile numbers start with 6-9
    assert "phone" not in result.detected_pii_categories


# ── Email ──


def test_should_detect_email_address() -> None:
    result = sanitize_text("Send reports to patient@gmail.com")
    assert result.pii_detected is True
    assert "email" in result.detected_pii_categories
    assert "[EMAIL_REDACTED]" in result.sanitized_text
    assert "patient@gmail.com" not in result.sanitized_text


def test_should_detect_email_with_subdomain() -> None:
    result = sanitize_text("Contact user@health.gov.in")
    assert result.pii_detected is True
    assert "email" in result.detected_pii_categories


# ── Name (English) ──


def test_should_detect_my_name_is_x() -> None:
    result = sanitize_text("My name is Ramesh Kumar")
    assert result.pii_detected is True
    assert "name" in result.detected_pii_categories
    assert "[NAME_REDACTED]" in result.sanitized_text


def test_should_detect_i_am_x() -> None:
    result = sanitize_text("I am Priya Sharma")
    assert result.pii_detected is True
    assert "name" in result.detected_pii_categories


def test_should_detect_call_me_x() -> None:
    result = sanitize_text("Call me Ankit")
    assert result.pii_detected is True
    assert "name" in result.detected_pii_categories


# ── Name (Hindi/Hinglish) ──


def test_should_detect_mera_naam_x_pattern() -> None:
    result = sanitize_text("mera naam Rahul hai")
    assert result.pii_detected is True
    assert "name_hindi" in result.detected_pii_categories


def test_should_detect_main_x_hoon_pattern() -> None:
    result = sanitize_text("main Suresh hoon")
    assert result.pii_detected is True
    assert "name_hindi" in result.detected_pii_categories


# ── Address ──


def test_should_detect_resident_of_x_pattern_english() -> None:
    result = sanitize_text("I am a resident of Delhi")
    assert result.pii_detected is True
    assert "address" in result.detected_pii_categories


def test_should_detect_living_in_x_pattern() -> None:
    result = sanitize_text("I am living in Mumbai")
    assert result.pii_detected is True
    assert "address" in result.detected_pii_categories


def test_should_detect_hindi_address_pattern_ka_nivasi() -> None:
    result = sanitize_text("Delhi ka nivasi hoon")
    assert result.pii_detected is True
    assert "address_hindi" in result.detected_pii_categories


# ── Reference IDs ──


def test_should_detect_ref_xxxxx_pattern() -> None:
    result = sanitize_text("My reference is REF-12345678")
    assert result.pii_detected is True
    assert "reference_id" in result.detected_pii_categories
    assert "[REF_ID_REDACTED]" in result.sanitized_text


def test_should_detect_pat_xxxx_pattern() -> None:
    result = sanitize_text("Patient ID: PAT-9876")
    assert result.pii_detected is True
    assert "reference_id" in result.detected_pii_categories


# ── Multiple PII categories ──


def test_should_detect_multiple_pii_categories_in_one_string() -> None:
    text = "My name is Ramesh Kumar, email is ramesh@test.com, phone 9876543210, Aadhaar 1234 5678 9012"
    result = sanitize_text(text)
    assert result.pii_detected is True
    assert len(result.detected_pii_categories) >= 3
    assert "ramesh@test.com" not in result.sanitized_text
    assert "9876543210" not in result.sanitized_text
    assert "1234 5678 9012" not in result.sanitized_text


# ── Language detection ──


def test_should_detect_hindi_from_devanagari_script() -> None:
    assert sanitize_text("मेरा नाम रमेश है").language == "hi"


def test_should_detect_hinglish_from_romanized_hindi_keywords() -> None:
    assert sanitize_text("mera naam hai Rahul").language == "hi-Latn"


def test_should_default_to_english_for_plain_english_text() -> None:
    assert sanitize_text("What is diabetes?").language == "en"


def test_should_use_localehint_when_no_script_indicators_present() -> None:
    assert sanitize_text("Hello there", "ta").language == "ta"


# ── Redaction metadata ──


def test_should_include_matched_values_in_redactionmetadata() -> None:
    result = sanitize_text("My PAN is ABCDE1234F")
    assert result.redaction_metadata is not None
    assert result.redaction_metadata.get("pan") is not None
    assert any(re.search("ABCDE1234F", v, re.I) for v in result.redaction_metadata["pan"])
