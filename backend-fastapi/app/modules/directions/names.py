"""Spelling-tolerant keys for Indian place names, in Roman and Devanagari.

'Chhainsa', 'CHAINSA', 'Chhansa' and 'छांसा' should all find the same village. Every spelling becomes a rough key
(vowels folded, the 'h' of aspirated letters dropped, doubled letters merged) and keys are compared. Devanagari is
first written in Roman letters with a small table, so no extra package is needed.
"""

from __future__ import annotations

import difflib
import re
from functools import lru_cache

DEVANAGARI = re.compile(r"[ऀ-ॿ]")

_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}  # fmt: skip
_NUKTA_CONS = {"ड": "r", "ढ": "rh", "क": "q", "ख": "kh", "ग": "g", "ज": "z", "फ": "f"}
# Single-character nukta letters (U+0958-U+095E) written as letter + nukta, so the tables below see them.
_PRECOMPOSED = {
    "\u0958": "\u0915\u093c",
    "\u0959": "\u0916\u093c",
    "\u095a": "\u0917\u093c",
    "\u095b": "\u091c\u093c",
    "\u095c": "\u0921\u093c",
    "\u095d": "\u0922\u093c",
    "\u095e": "\u092b\u093c",
}
_VOWELS = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऋ": "ri", "ऑ": "o",
}  # fmt: skip
_MATRAS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ृ": "ri", "ॉ": "o",
}  # fmt: skip
_NASAL = {"ं": "n", "ँ": "n"}
_VIRAMA, _NUKTA = "्", "़"
_FOLDS = (
    ("ou", "o"), ("au", "o"), ("oo", "u"), ("ee", "i"), ("aa", "a"), ("w", "v"), ("z", "j"), ("q", "k"), ("ph", "f"),
    ("y", "i"),
)  # fmt: skip


def deva_to_roman(text: str) -> str:
    """'मोहना' -> 'mohana', 'जवान' -> 'javan', 'छांसा' -> 'chhansa'. Rough, for matching only."""
    for a, b in _PRECOMPOSED.items():
        text = text.replace(a, b)
    out: list[str] = []
    chars = list(text)
    i = 0
    while i < len(chars):
        c = chars[i]
        if c in _CONS:
            nxt = chars[i + 1] if i + 1 < len(chars) else ""
            if nxt == _NUKTA:
                out.append(_NUKTA_CONS.get(c, _CONS[c]))
                i += 1
                nxt = chars[i + 1] if i + 1 < len(chars) else ""
            else:
                out.append(_CONS[c])
            if nxt in _MATRAS:
                out.append(_MATRAS[nxt])
                i += 1
            elif nxt == _VIRAMA:
                i += 1
            elif nxt and (nxt in _CONS or nxt in _NASAL):
                out.append("a")  # the inherent vowel inside a word; at the end it is not said ('जवान' -> 'javan')
        elif c in _VOWELS:
            out.append(_VOWELS[c])
        elif c in _NASAL:
            out.append(_NASAL[c])
        elif c == "ः":
            out.append("h")
        elif not DEVANAGARI.match(c):
            out.append(c)
        i += 1
    return "".join(out)


@lru_cache(maxsize=8192)
def name_key(text: str | None) -> str:
    """Spelling-tolerant key: 'Chhainsa(202)' and 'CHAINSA' come out alike. Devanagari is converted first."""
    t = text or ""
    if DEVANAGARI.search(t):
        t = deva_to_roman(t)
    t = t.lower()
    t = re.sub(r"\(.*?\)|\d+", " ", t)  # hadbast numbers like (13)
    t = re.sub(r"[^a-z]", "", t)
    for a, b in _FOLDS:
        t = t.replace(a, b)
    t = re.sub(r"([bcdgjkpt])h+", r"\1", t)  # dh->d, kh->k, chh->c (all the h's)
    # ड़ and ढ़ are written "d" or "r" ("gadhkheda" = "Garhkhera" = गढ़खेड़ा): after a vowel both become r
    t = re.sub(r"(?<=[aeiou])d", "r", t.replace("rh", "r"))
    t = re.sub(r"(.)\1+", r"\1", t)  # doubled letters
    return re.sub(r"n(?=[gk])", "", t)


@lru_cache(maxsize=8192)
def skeleton(text: str | None) -> str:
    """Consonants only: survives vowel spelling differences ('Mohna' / 'मोहना' -> 'mhn')."""
    return re.sub(r"[aeiou]", "", name_key(text))


@lru_cache(maxsize=65536)
def alike(a: str, b: str) -> float:
    """0..1: how alike two place-name spellings are."""
    ka, kb = name_key(a), name_key(b)
    if not ka or not kb:
        return 0.0
    full = difflib.SequenceMatcher(None, ka, kb).ratio()
    sa, sb = skeleton(a), skeleton(b)
    if min(len(sa), len(sb)) < 4:  # 'Pali' and 'Palla' share 'pl': too short to trust
        return full
    bones = difflib.SequenceMatcher(None, sa, sb).ratio()
    return max(full, bones * 0.9)  # consonants alone are weaker evidence
