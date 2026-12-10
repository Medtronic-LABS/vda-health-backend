"""Detect text that a PDF's broken font encoding has garbled.

Some PDFs (e.g. WHO PEN) embed fonts whose text layer extracts as every character shifted by a fixed
number of code points ("WKH" for "the", ":LWKLQ" for "Within"), with digits lost as U+FFFD (�).
Such text is never repaired here: the missing digits are clinical thresholds, so a repaired sentence
would still be unsafe (decision 10). Garbled blocks are re-read with OCR by parse, and anything still
garbled after that is flagged by clean and kept out of approve-all.
"""
import re

REPLACEMENT_CHAR = "�"

# Frequent English words. A garbled token that becomes one of these after a fixed shift is strong
# evidence of a broken encoding; ordinary text never matches, because shifting lowercase letters
# moves them out of the alphabet.
COMMON_WORDS = frozenset("""
a about after all also an and any are as at be been before but by can could do does each for from
had has have if in into is it its may more most must no not of on one only or other should such than
that the their them then there these they this those to under up use used using was were when where
which while who will with within without would
age blood care cases does dose high level low patient patients people person persons pressure risk
test treatment women years
""".split())

# Offsets to try. 29 is the common one (character = glyph index + 29); nearby values cover similar
# fonts. 32 is excluded: it only turns UPPERCASE into lowercase, which would flag every capitalized heading.
OFFSETS = [o for o in range(20, 40) if o != 32]
MIN_SHIFTED_WORDS = 2
TOKEN_RE = re.compile(r"\S+")
# Garbled lowercase letters land in the uppercase range, so a garbled token has no lowercase letters
# and at least two capital letters (or "[\]^" for shifted "xyz").
CANDIDATE_RE = re.compile(r"^[!-`{-~]*[A-Z\[\\\]^][!-`{-~]*[A-Z\[\\\]^][!-`{-~]*$")


def _shift(token: str, offset: int) -> str | None:
    """Shift every character, or None if any character would leave printable ASCII."""
    out = []
    for ch in token:
        code = ord(ch) + offset
        if not 32 < code < 127:
            return None
        out.append(chr(code))
    return "".join(out)


SHIFTED_WORD_RE = re.compile(r"^[(\"']*([A-Za-z][a-z]+)[.,;:)!?\"']*$")


def _word_after_shift(token: str, offset: int) -> str | None:
    """The common word this token becomes under the shift, if it becomes a clean one."""
    shifted = _shift(token, offset)
    m = SHIFTED_WORD_RE.match(shifted) if shifted else None
    word = m.group(1).lower() if m else None
    return word if word in COMMON_WORDS else None


def shifted_word_count(text: str) -> int:
    """Largest number of distinct common English words the text's tokens turn into under one shift.
    Distinct, so a repeated acronym that happens to map to a word ("CTG" -> "are") counts once."""
    tokens = {t for t in TOKEN_RE.findall(text) if CANDIDATE_RE.match(t)}
    if len(tokens) < MIN_SHIFTED_WORDS:
        return 0
    return max(len({w for t in tokens if (w := _word_after_shift(t, o))}) for o in OFFSETS)


def garbled_reason(text: str) -> str | None:
    """Why this text looks garbled, or None if it looks fine."""
    if REPLACEMENT_CHAR in text:
        return "unreadable characters (U+FFFD): digits or symbols were lost in extraction"
    if shifted_word_count(text) >= MIN_SHIFTED_WORDS:
        return "shifted characters from a broken font encoding"
    return None


def is_garbled(text: str) -> bool:
    return garbled_reason(text) is not None


def flag_blocks(blocks: list[dict]) -> dict[int, str]:
    """Index -> reason for every garbled block. Short garbled lines (a heading with one recognizable
    word) are only caught when their page already has clearly garbled blocks."""
    flagged = {i: r for i, b in enumerate(blocks) if (r := garbled_reason(b["text"]))}
    bad_pages = {blocks[i].get("page") for i in flagged} - {None}
    for i, b in enumerate(blocks):
        if i not in flagged and b.get("page") in bad_pages and shifted_word_count(b["text"]) >= 1:
            flagged[i] = "shifted characters from a broken font encoding (on a page with garbled text)"
    return flagged


def garbled_pages(blocks: list[dict]) -> list[int]:
    return sorted({blocks[i]["page"] for i in flag_blocks(blocks) if blocks[i].get("page") is not None})
