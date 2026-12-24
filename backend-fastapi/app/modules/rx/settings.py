"""Settings of the prescription module (photo -> privacy gateway -> AI reading -> rules -> ANM/MO review).

Read from the same environment / .env as the rest of the backend, through app.core.config. Every name starts with
RX_ so nothing is shared with the existing prescription feature: the module has its own Gemini key, its own sign-in
secret and its own on/off switch.
"""

from __future__ import annotations

from app.core.config import get_settings


def _text(name: str, default: str = "") -> str:
    value = get_settings().get(name)
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def enabled() -> bool:
    """RX_ENABLED=true turns the module's routes on; anything else answers 404 (off by default)."""
    return _text("RX_ENABLED").lower() == "true"


def gemini_key() -> str:
    """Paid-tier Gemini API key used only for reading MASKED photos."""
    return _text("RX_GEMINI_API_KEY")


def read_model() -> str:
    return _text("RX_READ_MODEL", "gemini-3.6-flash")


def read_thinking() -> str:
    """Main reading: high thinking (names 89% right on other clinics' prescriptions vs 79% without)."""
    return _text("RX_READ_THINKING", "high")


def check_thinking() -> str:
    """Check reading: no thinking (about 4 s); agreement with the main reading feeds the confidence score."""
    return _text("RX_CHECK_THINKING", "minimal")


def fallback_model() -> str:
    return _text("RX_FALLBACK_MODEL", "gemini-3.1-pro-preview")


def check_model() -> str:
    """Line cross-check and name suggestions (text only, no photo)."""
    return _text("RX_CHECK_MODEL", "gemini-3.5-flash-lite")


def auth_secret() -> str:
    """Signs staff sign-in tokens. At least 32 characters; without it nobody can sign in."""
    return _text("RX_AUTH_SECRET")


def max_upload_mb() -> int:
    return _int("RX_MAX_UPLOAD_MB", 15)


def _int(name: str, default: int) -> int:
    try:
        return max(1, int(_text(name, str(default))))
    except ValueError:
        return default


def link_days() -> int:
    """How long a patient's upload link works (days)."""
    return _int("RX_LINK_DAYS", 60)


def uploads_per_day() -> int:
    """At most this many photos per patient link in 24 hours."""
    return _int("RX_LINK_UPLOADS_PER_DAY", 5)
