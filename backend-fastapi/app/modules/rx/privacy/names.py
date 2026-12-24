"""Indian first names and surnames, to find a patient's name written WITHOUT a "Name:" label (2026-12-21).

On cards from other clinics the name is often written on its own line at the top or after "Mr" with no label;
OCR reads it as plain text. A word from this list marks the line as identity (it is blacked out, or the photo is
held back). Missing a name is the risk; masking a medicine that shares a word with a name only costs a line.

List: github.com/ByteBaker/indian-names (BSD-3-Clause), config/names/. A few English or clinical words that are
also names are left out (NOT_NAMES: "viral fever", "x-ray", "more").
"""

import re
from functools import lru_cache
from pathlib import Path

DIR = Path(__file__).resolve().parents[3] / "data" / "rx" / "names"
FILES = ("first.female.names", "first.male.names", "last.names")
NOT_NAMES = {"more", "bind", "rode", "viral", "ray", "harsh", "dave", "bunty", "amber", "rout", "mona"}
WORD = re.compile(r"[a-z]+")


@lru_cache(maxsize=1)
def names() -> frozenset[str]:
    out = set()
    for f in FILES:
        p = DIR / f
        if p.exists():
            out |= {w for w in (ln.strip().lower() for ln in p.open()) if re.fullmatch(r"[a-z]{3,}", w)}
    return frozenset(out - NOT_NAMES)


AFTER_NUMBER = re.compile(r"(?:\d|\bx)\s*([a-z]+)")


def has_name(text: str) -> bool:
    """A word from the names list, except one written right after a number or "x" ("x 7 dey" is OCR for "7 days",
    not the surname Dey: Kaggle card 55, 2026-12-22)."""
    t = text.lower()
    after_number = set(AFTER_NUMBER.findall(t))
    return any(w in names() and w not in after_number for w in WORD.findall(t) if len(w) >= 3)
