"""Regex PII redaction applied to every stored and downstream copy of a turn's text.
Ported from src/pii/services/development-pii-protection.service.ts (the class wired as 'IPiiProtectionService').

Patterns are the TS source verbatim, run with JavaScript semantics (app.core.jsregex). String.prototype.replace with a
callback is reproduced, including its argument quirk: for a one-group pattern the second argument is the match offset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import regex

from app.core.jsregex import js_re, js_test

# (category, pattern, flags, replacement)
PII_PATTERNS: list[tuple[str, str, str, str]] = [
    ("abha_number", r"\b\d{2}-\d{4}-\d{4}-\d{4}\b", "g", "[ABHA_NUMBER_REDACTED]"),
    ("abha_address", r"\b[a-zA-Z0-9.-]+@(sbx|abdm)\b", "gi", "[ABHA_ADDRESS_REDACTED]"),
    ("aadhaar", r"\b\d{4}\s\d{4}\s\d{4}\b|\b\d{12}\b", "g", "[AADHAAR_REDACTED]"),
    ("pan", r"\b[A-Z]{5}[0-9]{4}[A-Z]{1}\b", "gi", "[PAN_REDACTED]"),
    ("phone", r"(?:\+91[-\s]?)?\b[6-9]\d{9}\b|\+91[6-9]\d{9}\b", "g", "[PHONE_REDACTED]"),
    ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "g", "[EMAIL_REDACTED]"),
    (
        "name",
        r"\b(?:[Mm]y [Nn]ame [Ii]s|[Ii] [Aa]m|[Mm]yself|[Cc]all [Mm]e|[Ii]'m)\s+([A-Zऀ-ॿ][a-zऀ-ॿ]+"
        r"(?:\s+[A-Zऀ-ॿ][a-zऀ-ॿ]+)?)\b",
        "g",
        "[NAME_REDACTED]",
    ),
    (
        "name_hindi",
        r"(?:मेरा नाम|mera naam)\s+([a-zA-Zऀ-ॿ]+)(?:\s+(?:hoon|hu|है|hai|हूँ))?|(?:main|mein|मैं)\s+"
        r"([a-zA-Zऀ-ॿ]+)\s+(?:hoon|hu|हूँ)",
        "gi",
        "[NAME_REDACTED]",
    ),
    (
        "address",
        r"\b(?:resident of|living in|lives at|lives in)\s+([A-Za-z\s,.-]{3,30})\b",
        "gi",
        "[ADDRESS_REDACTED]",
    ),
    (
        "address_hindi",
        r"([a-zA-Zऀ-ॿ\s,.-]{3,30})\s*(?:ka nivasi|ka niwasi|ka resident|mein rehta|mein rehti|me rehta|"
        r"me rehti|का निवासी|में रहता|में रहती)",
        "gi",
        "[ADDRESS_REDACTED]",
    ),
    ("reference_id", r"\b(?:REF|ACC|ID|PAT)-\d{4,10}\b", "gi", "[REF_ID_REDACTED]"),
]
_CALLBACK_CATEGORIES = {"name", "name_hindi", "address", "address_hindi"}


@dataclass
class PiiDetectionResult:
    sanitized_text: str
    detected_pii_categories: list[str]
    pii_detected: bool
    redaction_metadata: dict[str, Any] = field(default_factory=dict)
    status: str = "SUCCESS"
    language: str = "en"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sanitizedText": self.sanitized_text,
            "detectedPiiCategories": self.detected_pii_categories,
            "piiDetected": self.pii_detected,
            "redactionMetadata": self.redaction_metadata,
            "status": self.status,
            "language": self.language,
        }


def _callback_replace(rx: regex.Pattern[str], text: str, replacement: str) -> str:
    """text.replace(/re/g, (match, p1, p2) => { const c = p1 || p2; ... }) with JS argument positions."""

    def repl(m: regex.Match[str]) -> str:
        groups = m.groups()
        p1: Any = groups[0] if groups else m.start()
        p2: Any = groups[1] if len(groups) > 1 else m.start()  # one group: the 2nd argument is the offset
        captured = p1 or p2  # undefined/"" falls through to p2; an offset of 0 is falsy too
        if isinstance(captured, str) and captured:
            return str(m.group(0)).replace(captured, replacement, 1)
        return str(replacement)

    return rx.sub(repl, text)


def _literal(value: str) -> Any:
    def repl(_m: regex.Match[str]) -> str:
        return value

    return repl


def sanitize_text(text: str | None, locale_hint: str | None = None) -> PiiDetectionResult:
    if not text:
        return PiiDetectionResult("", [], False, {}, "SUCCESS", locale_hint or "en")
    language = "en"
    if js_test(r"[ऀ-ॿ]", "", text):
        language = "hi"
    elif js_test(r"\b(seene|mein|hai|hoon|rehta|rehti|dard|ka|naam|bahut|tez|dikkat|lakshan|khoon|hu)\b", "i", text):
        language = "hi-Latn"
    elif locale_hint:
        language = locale_hint
    sanitized = text
    categories: list[str] = []
    metadata: dict[str, Any] = {}
    for category, pattern, flags, replacement in PII_PATTERNS:
        rx = js_re(pattern, flags.replace("g", ""))
        matches = [m.group(0) for m in rx.finditer(sanitized)]
        if not matches:
            continue
        categories.append(category)
        metadata[category] = matches
        if category in _CALLBACK_CATEGORIES:
            sanitized = _callback_replace(rx, sanitized, replacement)
        else:
            sanitized = rx.sub(_literal(replacement), sanitized)  # a plain string, no $-substitution
    return PiiDetectionResult(
        sanitized, list(dict.fromkeys(categories)), bool(categories), metadata, "SUCCESS", language
    )
