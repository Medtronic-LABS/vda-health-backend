"""Stage 1 deterministic terminology and canonical scheme resolver.

Ported from src/knowledge/services/terminology-resolver.service.ts. Maps patient abbreviations, transliterations and
regional synonyms to canonical scheme codes and replaces bureaucratic acronyms in output text.

The regular expressions are the old JavaScript ones, translated by `js_regex` so that `\\b`, `\\d` and `\\w` stay
ASCII-only, `\\s` keeps the ECMAScript whitespace set and `$` only matches at the very end of the input.
"""

from __future__ import annotations

import re
from typing import Literal

from app.core.jstext import JS_WS, js_trim

CanonicalSchemeCode = Literal["PM-JAY", "HIMCARE", "PMBJP"]
SchemeInformationType = str

_W = "A-Za-z0-9_"
_B = f"(?:(?<=[{_W}])(?![{_W}])|(?<![{_W}])(?=[{_W}]))"


def js_regex(source: str, flags: str = "") -> re.Pattern[str]:
    """Compile a JavaScript regex source with JavaScript meaning for \\b \\d \\w \\s and `$`.

    `i` maps to re.IGNORECASE; `u` and `g` need no Python flag (global replace is re.sub's default).
    """
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(source):
        ch = source[i]
        if ch == "\\" and i + 1 < len(source):
            nxt = source[i + 1]
            if nxt == "b" and not in_class:
                out.append(_B)
            elif nxt == "d":
                out.append("0-9" if in_class else "[0-9]")
            elif nxt == "w":
                out.append(_W if in_class else f"[{_W}]")
            elif nxt == "s":
                out.append(JS_WS if in_class else f"[{JS_WS}]")
            else:
                out.append(source[i : i + 2])
            i += 2
            continue
        if ch == "[" and not in_class:
            in_class = True
        elif ch == "]" and in_class:
            in_class = False
        elif ch == "$" and not in_class:
            out.append(r"\Z")
            i += 1
            continue
        out.append(ch)
        i += 1
    return re.compile("".join(out), re.IGNORECASE if "i" in flags else 0)


_HIMCARE = js_regex(r"\b(?:him\s*care|himcare|himachali\s*health\s*card)\b|हिम\s*केयर|हिमकेयर", "iu")
_PMBJP = js_regex(
    r"\b(?:pmbjp|jan\s*aushadhi|janaushadhi|pradhan\s*mantri\s*bhartiya\s*janaushadhi)\b|जन\s*औषधि|पीएमबीजेपी", "iu"
)
_PMJAY = js_regex(
    r"\b(?:ab[\s-]*pm[\s-]*jay|abpmj(?:ay)?|pm[\s-]*jay|ayushman(?:\s+bharat)?|aayushman(?:\s+bharat)?|jan\s*arogya|"
    r"pradhan\s*mantri\s*jan\s*arogya|golden\s*card|5\s*lakh\s*(?:wala\s*)?(?:card|yojana|scheme|ilaj))\b|"
    r"आयुष्मान(?:\s*भारत)?|पीएम[\s-]*जेएवाई|पीएमजेएवाई|जन\s*आरोग्य|गोल्डन\s*कार्ड|एबीपीएमजे",
    "iu",
)
_CLINICAL_OR_EMERGENCY = js_regex(
    r"\b(?:chest\s*pain|breathing|unconscious|suicide|self[\s-]*harm|missed\s*dose|double\s*dose|"
    r"stop\s*(?:my\s*)?medicine|change\s*(?:my\s*)?dose)\b|सीने\s*में\s*दर्द|सांस|बेहोश|आत्महत्या|दवा\s*बंद|खुराक\s*बदल",
    "iu",
)
_FACILITY_LOCATION_SEARCH = js_regex(
    r"\b(?:hospitals?\s+in|hospitals?\s+near|find\s+(?:a\s+)?hospital|nearest\s+hospital|kaun\s+sa\s+hospital)\b|"
    r"में\s+अस्पताल|नज़दीकी\s+अस्पताल|पास\s+का\s+अस्पताल",
    "iu",
)
_AVAILABILITY = js_regex(
    r"\b(?:which\s+schemes?|what\s+schemes?|available\s+schemes?|schemes?\s+in\s+my\s+state|kaun\s*si\s*yojana|"
    r"konsi\s*yojna)\b|कौन[\s-]*कौन\s*सी\s*योजना|कौन\s*सी\s*योजनाएं|उपलब्ध\s*योजना",
    "iu",
)
_DOCUMENTS = js_regex(
    r"\b(?:documents?|kagaz|id\s*proof|identity\s*proof|papers?|what\s+to\s+bring)\b|"
    r"दस्तावेज|दस्तावेज़|कागज|कागज़|प्रमाण\s*पत्र",
    "iu",
)
_APPLICATION = js_regex(
    r"\b(?:apply|application|enrol+l?(?:ment)?|register|registration|card\s*(?:creation|ban\w*|kaise)|"
    r"how\s+to\s+get\s+(?:a\s+)?card|kahan\s+banega)\b|कैसे\s*(?:अप्लाई|आवेदन|बनवाएं|बनवाएँ|बनेगा)|आवेदन|पंजीकरण|"
    r"कार्ड\s*(?:बन|बनवा|कैसे)",
    "iu",
)
_EVERY_HOSPITAL = js_regex(
    r"\b(?:every\s+hospital|all\s+hospitals?|any\s+hospital|har\s+hospital|sabhi\s+hospital|kisi\s+bhi\s+hospital)\b|"
    r"हर\s+अस्पताल|सभी\s+अस्पताल|किसी\s+भी\s+अस्पताल",
    "iu",
)
_ELIGIBILITY = js_regex(
    r"\b(?:eligible|eligibility|who\s+can\s+get|am\s+i\s+eligible|qualify|patrata|kisko\s+milta|kaun\s+le\s+sakta)\b|"
    r"पात्र|पात्रता|किसे\s*मिलता|कौन\s*पात्र",
    "iu",
)
_BENEFITS = js_regex(
    r"\b(?:benefits?|coverage|cover|limit|amount|5\s*lakh|free\s*treatment|cashless|operation|surgery|"
    r"hospitali[sz](?:ation|ed)|fayde|labh|ilaj)\b|लाभ|फायदे|फ़ायदे|कवर|5\s*लाख|मुफ्त\s*इलाज|कैशलेस|ऑपरेशन|सर्जरी|भर्ती",
    "iu",
)

_DEVANAGARI = js_regex(r"[ऀ-ॿ]", "u")
_EHCP_FULL = js_regex(r"\bEmpanelled\s+Health\s+Care\s+Providers?\s*\(\s*EHCPs?\s*\)", "giu")
_EHCP_PAREN = js_regex(r"\s*\(\s*EHCPs?\s*\)", "giu")
_EHCP = js_regex(r"\bEHCPs?\b", "gu")
_BIS_PAREN = js_regex(r"\s*\(\s*BIS\s*\)", "gu")
_PMAM = js_regex(r"\bPMAMs?\b", "gu")
_SPACE_BEFORE_PUNCT = js_regex(r"\s+([,.!?।॥;:])", "gu")
_MULTI_SPACE = js_regex(r" {2,}", "gu")


# ported from src/knowledge/services/terminology-resolver.service.ts
class TerminologyResolverService:
    def resolve_canonical_scheme(self, text: str | None) -> CanonicalSchemeCode | None:
        if not text:
            return None
        if _HIMCARE.search(text):
            return "HIMCARE"
        if _PMBJP.search(text):
            return "PMBJP"
        if _PMJAY.search(text):
            return "PM-JAY"
        return None

    def normalize_scheme_lookup_query(
        self, scheme_name: str | None = None, input_text: str | None = None
    ) -> str | None:
        """Normalises an arbitrary scheme string into the canonical DB lookup token ("PM-JAY", "HIMCARE", "PMBJP")."""
        from_scheme = self.resolve_canonical_scheme(scheme_name) if scheme_name else None
        if from_scheme:
            return from_scheme
        from_input = self.resolve_canonical_scheme(input_text) if input_text else None
        if from_input:
            return from_input
        return scheme_name or None

    def is_direct_scheme_query(self, text: str) -> bool:
        canonical = self.resolve_canonical_scheme(text)
        if not canonical:
            return False
        if _CLINICAL_OR_EMERGENCY.search(text):
            return False
        return not _FACILITY_LOCATION_SEARCH.search(text)

    def resolve_scheme_information_type(
        self,
        text: str,
        current_type: SchemeInformationType | None = None,
        canonical_scheme: CanonicalSchemeCode | None = None,
    ) -> SchemeInformationType | None:
        scheme = canonical_scheme or self.resolve_canonical_scheme(text)

        if _AVAILABILITY.search(text) and not scheme:
            return "SCHEME_AVAILABILITY"
        if _DOCUMENTS.search(text):
            return "SCHEME_DOCUMENTS"
        if _APPLICATION.search(text):
            return "SCHEME_APPLICATION"
        if _EVERY_HOSPITAL.search(text):
            return "SCHEME_BENEFITS"
        if _ELIGIBILITY.search(text):
            return "SCHEME_ELIGIBILITY"
        if _BENEFITS.search(text):
            return current_type if current_type and current_type != "SCHEME_UNKNOWN" else "SCHEME_BENEFITS"

        if current_type and current_type != "SCHEME_UNKNOWN":
            return current_type
        if scheme:
            return "SCHEME_OVERVIEW"
        return current_type

    def sanitize_bureaucratic_terms(self, text: str, language: str | None = None) -> str:
        if not text:
            return text
        is_hindi = bool(language is not None and language.startswith("hi")) or bool(_DEVANAGARI.search(text))
        text = _EHCP_FULL.sub("योजना से जुड़े अस्पताल" if is_hindi else "approved hospitals", text)
        text = _EHCP_PAREN.sub("", text)
        text = _EHCP.sub("योजना से जुड़े अस्पताल" if is_hindi else "approved hospitals", text)
        text = _BIS_PAREN.sub("", text)
        text = _PMAM.sub("आरोग्य मित्र" if is_hindi else "Arogya Mitra", text)
        text = _SPACE_BEFORE_PUNCT.sub(r"\1", text)
        text = _MULTI_SPACE.sub(" ", text)
        return js_trim(text)


terminology_resolver = TerminologyResolverService()
