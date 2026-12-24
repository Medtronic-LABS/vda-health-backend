"""Medicine names list: is the name the AI read a real Indian medicine? (2026-12-21; official sources 2026-12-22)

Used for (1) the confidence of a line (a name found in the list is more likely read right) and (2) a second look:
when the name is not in the list, the closest names are given to the reader, which looks at the photo again and
says which one is written, or keeps its reading. The name stays as the doctor wrote it (Dr. Garima's rule); the
list only catches misreadings ("Pantap" for "Pantop").

Lists (2026-12-22, user's decision: official sources only):
  config/medicine_names_official.txt  generic names from NLEM 2022, Jan Aushadhi (2110 generics), the NPPA price list
                                      and CDSCO new-drug / FDC lists (tools/build_official_names.py)
  config/medicine_short_forms.txt     short forms of generic names (PCM, Amlo, IFA ...): DRAFT, needs Dr. Garima's
                                      sign-off; a short form is "found" as its full generic name
The public GitHub list (config/medicine_names.txt, tools/build_medicine_names.py) is no longer used. There is no
official brand list, so brand names (Pan-D, Telma) are not found: those lines score on the two readings alone.
A combination ("Telmisartan + Amlodipine") is found when every drug word in it is in the list.
match("Tab. Amlo 5") -> {"key": "amlo", "found": True, "best": "Amlodipine", "kind": "s", ...}
"""

import difflib
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

CONFIG = Path(__file__).resolve().parents[2] / "data" / "rx"
FILES = (CONFIG / "medicine_names_official.txt",)
SHORT_FORMS = CONFIG / "medicine_short_forms.txt"
PREFIX = re.compile(
    r"^\s*(tab|tablet|t|cap|capsule|c|syp|syr|syrup|inj|injection|oint|ointment|gel|drops?|susp|"
    r"neb|inh|tr|lotion|cream|mdi|dpi|rotacap|nasal drops?|eye drops?|ear drops?)\b\.?\s*",
    re.I,
)
LEADING_AMOUNT = re.compile(r"^\s*[\d.,/]+\s*%?\s*")  # "0.9% NaCl" -> "NaCl"


FORM_WORDS = re.compile(
    r"\b(tablets?|capsules?|syrup|suspension|injection|cream|gel|ointment|drops?|eye|ear|nasal|"
    r"spray|solution|lotion|powder|sachet|inhaler|rotacap|respules|infusion|oral|gum|paint|mouth|"
    r"wash|gargle|lozenges?|granules|liquid|jelly)\b"
)


def key(name: str) -> str:
    """Letters of the name before its first number, without form words: "Tab. Pan-D 40" -> "pand",
    "Hexigel gum paint" -> "hexigel"."""
    t = PREFIX.sub("", LEADING_AMOUNT.sub("", (name or "").lower()))
    t = re.split(r"\d", t, maxsplit=1)[0]
    t = FORM_WORDS.sub(" ", t)
    return re.sub(r"[^a-z]", "", t)


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, tuple[str, str]], dict[str, list[str]]]:
    names: dict[str, tuple[str, str]] = {}
    by_first: defaultdict[str, list[str]] = defaultdict(list)
    for f in FILES:
        if not f.exists():
            continue
        for ln in f.open():
            if ln.startswith("#") or "\t" not in ln:
                continue
            kind, name = ln.rstrip("\n").split("\t", 1)
            k = re.sub(r"[^a-z]", "", name)
            if len(k) >= 3 and k not in names:
                names[k] = (kind, name)
                by_first[k[0]].append(k)
    if SHORT_FORMS.exists():
        for ln in SHORT_FORMS.open():
            if ln.startswith("#") or "\t" not in ln:
                continue
            short, full = ln.split("#", 1)[0].rstrip().split("\t")[:2]
            k = key(short)
            if len(k) >= 3:
                names[k] = ("s", full.strip())
                by_first[k[0]].append(k)
    return names, by_first


def _all_words_known(name: str, names: dict[str, tuple[str, str]]) -> bool:
    """A combination ("Telmisartan + Amlodipine 40/5") is known when each drug word (4+ letters) is."""
    t = PREFIX.sub("", (name or "").lower())
    t = FORM_WORDS.sub(" ", re.split(r"\d", t, maxsplit=1)[0])
    ws = [w for w in re.findall(r"[a-z]{4,}", t) if w not in {"with", "plus", "and"}]
    return len(ws) >= 2 and all(w in names for w in ws)


def match(name: str, n: int = 3) -> dict[str, Any]:
    names, by_first = _index()
    k = key(name)
    out = {"key": k, "found": False, "best": None, "score": 0.0, "candidates": []}
    if len(k) < 3:
        return out
    if k in names:
        out.update(found=True, best=names[k][1], score=1.0, candidates=[names[k][1]], kind=names[k][0])
        return out
    if _all_words_known(name, names):
        out.update(found=True, best=name, score=1.0, candidates=[name], kind="g")
        return out
    sm = difflib.SequenceMatcher(autojunk=False)
    sm.set_seq2(k)
    scored = []
    for c in by_first.get(k[0], []):
        if abs(len(c) - len(k)) > 3:
            continue
        sm.set_seq1(c)
        if sm.real_quick_ratio() < 0.7 or sm.quick_ratio() < 0.7:
            continue
        r = sm.ratio()
        if r >= 0.7:
            scored.append((r, c))
    scored.sort(reverse=True)
    if scored:
        out.update(
            best=names[scored[0][1]][1], score=round(scored[0][0], 3), candidates=[names[c][1] for _r, c in scored[:n]]
        )
    return out
