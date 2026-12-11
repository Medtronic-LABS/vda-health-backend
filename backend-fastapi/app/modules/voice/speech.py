"""sanitizeForSpeech: final deterministic cleanup of patient-facing text before a TTS provider.
Ported from src/voice/tts/sanitize-for-speech.ts."""

from __future__ import annotations

from collections.abc import Callable

import regex

from app.core.jsregex import js_re
from app.core.jstext import js_trim


def _replacer(replacement: str) -> Callable[[regex.Match[str]], str]:
    """String.prototype.replace with a literal replacement where `$1` is the only special pattern used."""

    def sub(match: regex.Match[str]) -> str:
        return replacement.replace("\\1", match.group(1) or "") if "\\1" in replacement else replacement

    return sub


def sanitize_for_speech(value: str, language_code: str) -> str:
    hindi = language_code.startswith("hi")
    website = "वेबसाइट की जानकारी स्क्रीन पर देखें" if hindi else "See the website on screen"
    email = "ईमेल पता स्क्रीन पर देखें" if hindi else "See the email address on screen"
    steps: list[tuple[str, str, str]] = [
        (r"\[([^\]]+)\]\(https?:\/\/[^\s)]+\)", "giu", r"\1"),
        (r"https?:\/\/[^\s<>]+|\bwww\.[^\s<>]+", "giu", website),
        (r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "giu", email),
        (r"^(?:\s*[-*•▪◦]+\s+|\s*\d+[.)]\s+)", "gmu", ""),
        (r"\*\*|__|~~|`|^\s{0,3}#{1,6}\s+", "gmu", ""),
        (
            r"\bEmpanelled\s+Health\s+Care\s+Providers?\s*\(\s*EHCPs?\s*\)",
            "giu",
            "योजना से जुड़े अस्पताल" if hindi else "approved hospitals",
        ),
        (
            r"\s*\(\s*(?:EHCPs?|AB[\s-]*PM[\s-]*JAY|PM[\s-]*JAY|BIS|CSC|PMAMs?|SECC(?:\s*2011)?|[A-Za-z\s.,/&'-]{2,60})\s*\)",
            "gu",
            "",
        ),
        (r"\b(?:AB[\s-]*)?PM[\s-]?JAY\b", "giu", "आयुष्मान भारत योजना" if hindi else "Ayushman Bharat scheme"),
        (r"\bEHCPs?\b", "giu", "योजना से जुड़े अस्पताल" if hindi else "approved hospital"),
        (r"\bPMAMs?\b", "gu", "आरोग्य मित्र" if hindi else "Arogya Mitra"),
        (r"\bCSC\b", "gu", "कॉमन सर्विस सेंटर" if hindi else "Common Service Centre"),
        (r"\bHbA1c\b", "giu", "एच बी ए वन सी" if hindi else "H B A one C"),
        (r"\s+([,.!?।॥;:])", "gu", r"\1"),
        (r"([,.!?।॥;:]){2,}", "gu", r"\1"),
        (r"[\t ]+", "gu", " "),
        (r"\s*\n\s*", "gu", " "),
    ]
    cleaned = value
    for pattern, flags, replacement in steps:
        cleaned = js_re(pattern, flags).sub(_replacer(replacement), cleaned)
    cleaned = js_trim(cleaned)
    sentences = js_re(r"(?<=[.!?।॥])\s+", "u").split(cleaned)
    kept = [s for i, s in enumerate(sentences) if i == 0 or js_trim(s).lower() != js_trim(sentences[i - 1]).lower()]
    return js_trim(" ".join(kept))
