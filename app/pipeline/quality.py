"""Automatic quality checks before document approval.

Reviewers approve whole documents; they do not see individual passages. So any passage with one of
these flags is kept out of search automatically, and the approver sees counts and pages in the report:

  unreadable_text  garbled text (broken font encoding) that OCR did not fix
  medicine_dose    a medicine with a dose or strength (patients must never receive doses)
  too_short        a fragment with almost no content (leftover labels, single words)
  oversize         still far above the size limit after splitting (rare)
  form_fragment    recovered text (that Docling left out) that is part of a form: blanks, Y/N, scores
                   ("No 0 Yes 1", "Write Score"); e.g. CBAC scoring lines, which patients must not get
"""
import re
from collections import Counter

import yaml

from .. import config
from ..rag import safety


def _dose_patterns() -> tuple[re.Pattern, re.Pattern]:
    with open(config.CONFIG_DIR / "quality_rules.yaml", encoding="utf-8") as f:
        rules = yaml.safe_load(f) or {}
    medicines = rules.get("medicines") or []
    med = re.compile(r"\b(" + "|".join(re.escape(m) for m in medicines) + r")\b", re.IGNORECASE)
    dose = re.compile(rules.get("dose_pattern", r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|µg|iu|units?)\b"), re.IGNORECASE)
    return med, dose


FORM_RE = re.compile(r"_{3,}|\bY/N\b|circle (any|all)|write score|\bno\s*0\s*yes\s*[1-9]\b|mark the area|question range",
                     re.IGNORECASE)
SCORE_ROW_RE = re.compile(r"[a-z] [0-4] [A-Z].* [0-4]$")   # "... in a week 0 Less than ... in a week 1"


def check(records: list[dict], max_words: int) -> tuple[list[dict], dict]:
    med, dose = _dose_patterns()
    for r in records:
        flags = []
        body = r["text"].split("\n", 1)[-1]
        if r.get("garbled"):
            flags.append("unreadable_text")
        # English rules from quality_rules.yaml, plus the answer dose check (English and Hindi:
        # मिलीग्राम, गोली, Hindi medicine names), so Hindi documents get the same protection
        if (med.search(body) and dose.search(body)) or safety.states_dose(body):
            flags.append("medicine_dose")
        if len(re.findall(r"[A-Za-zऀ-ॿ]{2,}", body)) < 6:
            flags.append("too_short")
        if r["word_count"] > max_words * 3:
            flags.append("oversize")
        if r.get("recovered") and (FORM_RE.search(body) or SCORE_ROW_RE.search(body.strip())):
            flags.append("form_fragment")
        r["flags"] = flags

    counts = Counter(f for r in records for f in r["flags"])
    pages = {f: sorted({p for r in records if f in r["flags"] for p in (r["page_start"], r["page_end"]) if p})
             for f in counts}
    report = {
        "passages_total": len(records),
        "passages_searchable": sum(1 for r in records if not r["flags"]),
        "passages_excluded": sum(1 for r in records if r["flags"]),
        "excluded_by_reason": dict(counts),
        "pages_by_reason": pages,
        "headings": len({r["heading_path"] for r in records}),
        "tables": sum(1 for r in records if r["kind"] == "table"),
        "average_words": round(sum(r["word_count"] for r in records) / len(records)) if records else 0,
    }
    return records, report
