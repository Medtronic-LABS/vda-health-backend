"""Pure rules from AiOrchestratorService (TS lines 1897-2191): scopedSchemeFacts and detectIdentityMismatch,
ported line by line and pinned by differential tests against the old class."""

from __future__ import annotations

import unicodedata
from typing import Any

from app.core.jsregex import js_re
from app.core.jstext import collapse_ws, js_str, js_trim


def _g(scheme: Any, key: str) -> Any:
    """Read a Scheme entity field by its TS (camelCase) name from a dict or an ORM row."""
    if isinstance(scheme, dict):
        return scheme.get(key)
    snake = "".join(f"_{c.lower()}" if c.isupper() else c for c in key)
    return getattr(scheme, snake, None)


def scoped_scheme_facts(schemes: list[Any], scope: str | None = None) -> str:
    relevant = schemes if scope == "SCHEME_AVAILABILITY" else schemes[:3]
    lines = []
    for s in relevant:
        state = _g(s, "state")
        facts = [
            f"Scheme: {js_str(_g(s, 'name'))}",
            f"Scope: {js_str(_g(s, 'geographyScope'))}{f' ({js_str(state)})' if state else ''}",
        ]

        def add(label: str, key: str, s: Any = s, facts: list[str] = facts) -> None:
            value = _g(s, key)
            if value:
                facts.append(f"{label}: {js_str(value)}")

        if scope == "SCHEME_OVERVIEW":
            add("Overview", "description")
            add("Benefits", "benefitsDescription")
            add("Coverage", "coverageInformation")
            add("Eligibility criteria", "eligibilityCriteria")
            add("Helpline", "helpline")
        elif scope == "SCHEME_ELIGIBILITY":
            add("Eligibility criteria", "eligibilityCriteria")
            facts.append("Personal eligibility status: ELIGIBILITY_CHECK_REQUIRED. Do not say the patient is eligible.")
        elif scope == "SCHEME_DOCUMENTS":
            docs = _g(s, "requiredDocuments")
            facts.append(
                f"Required documents: {', '.join(js_str(d) for d in docs)}"
                if docs
                else "Required documents: not confirmed by this structured source"
            )
        elif scope == "SCHEME_APPLICATION":
            add("Application process", "applicationProcess")
            add("Official route", "officialUrl")
            add("Helpline", "helpline")
        elif scope == "SCHEME_BENEFITS":
            add("Benefits", "benefitsDescription")
            add("Coverage", "coverageInformation")
        elif scope == "SCHEME_COMPARISON":
            add("Overview", "description")
        lines.append(" | ".join(facts))
    return "\n".join(lines)


NON_NAME_WORDS = {
    "sick", "ill", "fine", "okay", "ok", "good", "well", "better", "worse", "diabetic", "pregnant", "having", "feeling",
    "suffering", "experiencing", "taking", "asking", "here", "back", "new", "not", "tired", "dizzy", "worried", "in",
    "at", "with", "a", "an", "the", "patient", "user", "theek", "thik", "bimar", "beemar", "pareshan", "dard", "khush",
    "accha", "achha", "sahi", "ready", "calling", "writing", "typing", "speaking", "looking", "searching", "wondering",
    "confused", "doctor", "dr", "madad", "help", "koshish", "aaya", "aayi", "bataiye", "bol", "boliye",
}  # fmt: skip
SELF_PATTERNS = [
    (r"\b(?:main|mein|mai)\s+([a-zA-Zऀ-ॿ]+(?:\s+[a-zA-Zऀ-ॿ]+)?)\s+(?:hoon|hu|hun)\b", "i"),
    (r"\bhum\s+([a-zA-Zऀ-ॿ]+(?:\s+[a-zA-Zऀ-ॿ]+)?)\s+hain\b", "i"),
    (r"\b(?:mera|hamara)\s+naam\s+(?:bhi\s+)?([a-zA-Zऀ-ॿ]+(?:\s+[a-zA-Zऀ-ॿ]+)?)\s+hai\b", "i"),
    (r"\b(?:i\s*am|i'm|im)\s+([a-zA-Z]+(?:\s+[a-zA-Z]+)?)(?:\s+and|\s*,|\s*\.|\s*$|\s+here|\s+speaking|\s+from)", "i"),
    (r"\b(?:my\s+name\s+is|call\s+me)\s+([a-zA-Z]+(?:\s+[a-zA-Z]+)?)", "i"),
    (r"\b(?:switch\s+to|acting\s+as|speaking\s+as)\s+([a-zA-Z]+(?:\s+[a-zA-Z]+)?)", "i"),
]
CORRECTION_PATTERNS = [
    (r"\b(?:i\s*(?:am|ak)|i'm|im)\s+not\s+[a-z]+(?:\s+[a-z]+)?\s+(?:but|rather)\s+([a-z]+(?:\s+[a-z]+)?)(?:\b|$)", "i"),
    (
        r"\b(?:main|mein|mai|hum)\s+[a-z]+(?:\s+[a-z]+)?\s+(?:nahi|nahin|nhi|nai)\s+([a-z]+(?:\s+[a-z]+)?)\s+(?:hoon|hu|hun|hain)\b",
        "i",
    ),
    (r"मैं\s+[ऀ-ॿ]+(?:\s+[ऀ-ॿ]+)?\s+नहीं\s+([ऀ-ॿ]+(?:\s+[ऀ-ॿ]+)?)\s+हूँ", "u"),
]
HONORIFICS = {"ji", "shri", "smt", "mr", "mrs", "ms", "dr"}


def _first_word(claim: str) -> str:
    return js_re(r"\s+").split(claim)[0].lower()


def _tokens(name: str) -> list[str]:
    cleaned = js_re(r"[^a-z0-9ऀ-ॿ\s]", "g").sub("", name.lower())
    return [w for w in js_re(r"\s+").split(cleaned) if len(w.encode("utf-16-le")) // 2 > 1]


def detect_identity_mismatch(input_text: str, authorized_name: str | None = None) -> dict[str, Any]:
    if not authorized_name:
        return {"isMismatch": False}
    trimmed = js_trim(collapse_ws(js_re(r"[’‘]", "g").sub("'", unicodedata.normalize("NFKC", input_text))))
    if not trimmed:
        return {"isMismatch": False}
    claim: str | None = None
    for pattern, flags in CORRECTION_PATTERNS:
        m = js_re(pattern, flags).search(trimmed)
        candidate = js_trim(m.group(1)) if m and m.group(1) else None
        if candidate and _first_word(candidate) not in NON_NAME_WORDS:
            claim = candidate
            break
    if not claim:
        for pattern, flags in SELF_PATTERNS:
            m = js_re(pattern, flags).search(trimmed)
            if m and m.group(1):
                candidate = js_trim(m.group(1))
                if _first_word(candidate) not in NON_NAME_WORDS:
                    claim = candidate
                    break
    if not claim:
        return {"isMismatch": False}
    auth = _tokens(authorized_name)
    claimed = _tokens(claim)
    if not claimed:
        return {"isMismatch": False}
    if any(t in auth for t in claimed):
        return {"isMismatch": False}
    non_honorific = [t for t in claimed if t not in HONORIFICS]
    if non_honorific and any(t in auth for t in non_honorific):
        return {"isMismatch": False}
    return {"isMismatch": True, "claimedName": claim, "authorizedName": authorized_name}
