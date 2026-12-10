"""Checks that never use the LLM: emergencies and BP values (before retrieval), and doses in the
LLM's answer (after it).
Wording and thresholds come from config/safety_rules.yaml (drafts needing clinical sign-off)."""
import re

import yaml

from .. import config
from ..util import normalize_text

READING_RE = re.compile(r"(?<!\d)(\d{2,3})\s*(?:/|over|by|बटा)\s*(\d{2,3})(?!\d)", re.IGNORECASE)


def _rules() -> dict:
    with open(config.CONFIG_DIR / "safety_rules.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def check(question: str, language: str) -> dict | None:
    """A fixed reply ({"status", "answer"}) if the question is an emergency or gives a BP reading."""
    rules = _rules()
    text = normalize_text(question).lower()

    em = rules.get("emergency") or {}
    if any(re.search(p, text, re.IGNORECASE) for p in em.get("patterns") or []):
        return {"status": "emergency", "answer": em["reply"][language]}

    bp = rules.get("bp_values") or {}
    m = READING_RE.search(text)
    if bp and m and re.search(bp["mentions"], text, re.IGNORECASE):
        sys_, dia = int(m.group(1)), int(m.group(2))
        if 50 <= sys_ <= 300 and 30 <= dia <= 200 and sys_ > dia:
            if sys_ >= bp["high"]["systolic"] or dia >= bp["high"]["diastolic"]:
                band = "high"
            elif sys_ < bp["low"]["systolic"] or dia < bp["low"]["diastolic"]:
                band = "low"
            else:
                band = "normal"
            return {"status": "bp_value",
                    "answer": bp["reply"][band][language].format(reading=f"{sys_}/{dia}")}
    return None


def _medicine_names() -> list[str]:
    with open(config.CONFIG_DIR / "quality_rules.yaml", encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("medicines") or []


def states_dose(answer: str) -> bool:
    """True if an answer states a medicine dose or a number of tablets (it must then not be shown)."""
    rules = _rules().get("answer_dose_check") or {}
    if not rules:
        return False
    text = normalize_text(answer)
    if re.search(rules["tablet_count"], text, re.IGNORECASE):
        return True
    if not re.search(rules["dose_amount"], text, re.IGNORECASE):
        return False
    names = _medicine_names()
    if names and re.search(r"\b(" + "|".join(re.escape(m) for m in names) + r")\b", text, re.IGNORECASE):
        return True
    if any(n in text for n in rules.get("medicine_names_hi") or []):
        return True
    return bool(re.search(rules["medicine_words"], text, re.IGNORECASE))
