"""Kruti Dev 010 (legacy Hindi font) -> Unicode Devanagari.

Kruti Dev PDFs store Hindi as Latin characters ("d" = क, "k" = ा). Converting needs three steps:
  1. character mapping, longest sequences first (MAP below);
  2. clean-up: a half letter + "ा/ो/ौ" is the full letter ("Fk" = थ), so "्ा" is dropped etc.;
  3. reordering: "ि" (typed "f") comes BEFORE its consonant cluster in Kruti Dev, and the reph "र्"
     (typed "Z") comes AFTER its syllable; both are moved to their Unicode position.
`unknown_chars()` reports characters the map does not cover, so the map can be extended.

The output must be checked by a Hindi reader before use (see tools/hindi_review.py).
"""
import re

# Order matters: longer / more specific sequences first.
MAP = [
    # nukta letters
    ("d+", "क़"), ("[+", "ख़्"), ("x+", "ग़"), ("T+", "ज़्"), ("t+", "ज़"), ("M+", "ड़"),
    ("<+", "ढ़"), ("Q+", "फ़"), (";+", "य़"), ("j+", "ऱ"), ("u+", "ऩ"), ("¶+", "फ़्"),
    # conjuncts and special glyphs
    ("Ù", "त्त्"), ("Ÿ", "त्त्"), ("ä", "क्त"), ("Dr", "क्त"), ("–", "दृ"), ("—", "कृ"), ("Ñ", "कृ"), ("é", "न्न"),
    ("™", "न्न्"), ("à", "ह्न"), ("á", "ह्य"), ("â", "हृ"), ("ã", "ह्म"), ("ºz", "ह्र"), ("º", "ह्"),
    ("í", "द्द"), ("Ì", "द्द"), ("{", "क्ष्"), ("«", "त्र्"), ("=", "त्र"),
    ("Nî", "छ्य"), ("Vî", "ट्य"), ("Bî", "ठ्य"), ("Mî", "ड्य"), ("<î", "ढ्य"), ("|", "द्य"),
    ("K", "ज्ञ"), ("}", "द्व"), ("J", "श्र"), ("Vª", "ट्र"), ("Mª", "ड्र"), ("<ª", "ढ्र"), ("Nª", "छ्र"),
    ("Ø", "क्र"), ("Ý", "फ्र"), ("æ", "द्र"), ("ç", "प्र"), ("Á", "प्र"), ("xz", "ग्र"), ("#", "रु"),
    (":", "रू"), ("ô", "क्क"), ("ê", "ट्ट"), ("Í", "ट्ट"), ("ë", "ट्ठ"), ("Î", "ट्ठ"), ("ì", "ड्ड"),
    ("Ï", "ड्ड"), ("ï", "ड्ढ"), ("Ô", "ड्ढ"), (")", "द्ध"),
    # independent vowels
    ("v‚", "ऑ"), ("vks", "ओ"), ("vkS", "औ"), ("vk", "आ"), ("v", "अ"), ("b±", "ईं"), ("Ã", "ई"),
    ("bZ", "ई"), ("b", "इ"), ("m", "उ"), ("Å", "ऊ"), (",s", "ऐ"), (",", "ए"), ("_", "ऋ"),
    # dependent vowel signs that combine with "k" (must come before the consonants)
    ("ks", "ो"), ("kS", "ौ"), ("‚", "ॉ"),
    # consonants (full and half forms)
    ("d", "क"), ("D", "क्"), ("Ú", "क्"), ("[", "ख्"), ("x", "ग"), ("X", "ग्"), ("Ä", "घ"), ("?", "घ्"),
    ("³", "ङ"), ("p", "च"), ("P", "च्"), ("N", "छ"), ("t", "ज"), ("T", "ज्"), (">", "झ"), ("÷", "झ्"),
    ("Ö", "झ्"), ("¥", "ञ"), ("V", "ट"), ("B", "ठ"), ("M", "ड"), ("<", "ढ"), (".", "ण्"), ("r", "त"),
    ("R", "त्"), ("F", "थ्"), ("n", "द"), ("/", "ध्"), ("è", "ध्"), ("Ë", "ध्"), ("u", "न"), ("U", "न्"),
    ("i", "प"), ("I", "प्"), ("Q", "फ"), ("¶", "फ्"), ("ß", "फ्"), ("c", "ब"), ("C", "ब्"), ("H", "भ्"),
    ("e", "म"), ("E", "म्"), (";", "य"), ("¸", "य्"), ("j", "र"), ("y", "ल"), ("Y", "ल्"), ("G", "ळ"),
    ("o", "व"), ("O", "व्"), ("'", "श्"), ("Ü", "श्"), ('"', "ष्"), ("l", "स"), ("L", "स्"), ("g", "ह"),
    # remaining signs
    ("k", "ा"), ("h", "ी"), ("È", "ीं"), ("q", "ु"), ("w", "ू"), ("`", "ृ"), ("s", "े"), ("S", "ै"),
    ("a", "ं"), ("¡", "ँ"), ("%", "ः"), ("W", "ॅ"), ("~", "्"), ("+", "़"), ("z", "्र"), ("ª", "्र"),
    ("Þ", "्र"), ("î", "्य"), ("Ó", "्य"), ("·", "ऽ"), ("ñ", "॰"),
    # punctuation
    ("A", "।"), ("\\", "?"), ("]", ","), ("-", "."), ("&", "-"), ("¼", "("), ("½", ")"), ("¿", "{"),
    ("À", "}"), ("¾", "="), ("^", "‘"), ("*", "’"), ("@", "/"),
]

CONS = "कखगघङचछजझञटठडढणतथदधनपफबभमयरलळवशषसहक़ख़ग़ज़ड़ढ़फ़य़ऱऩ"
MATRA = "ािीुूृॅेैॉोौंँः़"
# A half letter followed by "k" is the full letter ("Fk" = थ, "{k" = क्ष). These pairs must be read before
# the vowel sign "ks" (ो): "{ks" is क्षे (क्ष + े), while a full letter + "ks" is ो ("jks" = रो).
HALF_PLUS_K = [(k + "k", v[:-1]) for k, v in MAP if len(k) <= 2 and v.endswith("्") and len(v) >= 2]
MAP = HALF_PLUS_K + MAP
_MAP_KEYS = sorted({k for k, _ in MAP}, key=len, reverse=True)
_ORDER = {k: i for i, (k, _) in enumerate(MAP)}
_MAP_KEYS = sorted(_MAP_KEYS, key=lambda k: (-len(k), _ORDER[k]))
_TOKEN = re.compile("|".join(re.escape(k) for k in _MAP_KEYS))
_LOOKUP = {}
for _k, _v in MAP:
    _LOOKUP.setdefault(_k, _v)
_CLUSTER = f"(?:[{CONS}]़?्)*[{CONS}]़?"
_HALF_KEYS = "|".join(re.escape(k[:-1]) for k, _ in HALF_PLUS_K)


def _map(text: str) -> str:
    return _TOKEN.sub(lambda m: _LOOKUP[m.group(0)], text)


PRE = [("’", "'"), ("‘", "'"), ("”", '"'), ("“", '"'),  # typographic quotes from PDF text extraction
       ("bZ", "Ã"),                                        # ई (contains the reph letter Z)
       ("b±", "Ãa"),                                       # ईं ("b±V" = ईंट); before the next rule
       ("±", "Za"),                                        # reph + anusvara ("dk;ks±" = कार्यों)
       ("f`", "`f")]                                       # ि typed before ृ ("of`)" = वृद्धि)
BULLET = re.compile(r"(?<!\S)[wly](?!\S)")                 # a lone w / l / y is a bullet glyph
SIGNS = "ािीुूृॅेैॉोौंँः"
I_MARK, REPH = "", ""                          # placeholders while mapping


def convert(text: str, bullets: bool = False) -> str:
    """bullets=True turns a lone w / l / y into "•" (only for plain text without font information;
    the PDF extractor identifies bullets by their Wingdings font instead)."""
    for a, b in PRE:
        text = text.replace(a, b)
    if bullets:
        text = BULLET.sub("•", text)
    # ि typed between a half letter and its "k" belongs after the full letter ("fLFfkr" = स्थिति, typed for "fLFkfr")
    text = re.sub("(" + _HALF_KEYS + ")fk", r"\1kf", text)
    text = text.replace("f", I_MARK).replace("Z", REPH)
    text = re.sub(r"[ \t]+" + REPH, REPH, text)          # reph separated from its syllable by a space
    out = _map(text)
    out = re.sub(rf"[ \t]+(?=[{SIGNS}़्])", "", out)       # spaces the PDF put before a vowel sign, halant, nukta
    # a vowel letter + its sign typed separately (often split by such a space): आ + ै = औ ("आैर" = और)
    out = out.replace("आै", "औ").replace("आे", "ओ").replace("एे", "ऐ")
    # a half letter followed by ा is the full letter; ो / ौ likewise keep only the vowel sign
    out = out.replace("्ा", "").replace("्ो", "ो").replace("्ौ", "ौ")
    # ... also when other signs were typed before the ा ("/wky" = ध्ूाल = धूल, "/ak" = ध्ंा = धं)
    out = re.sub("्([ुूृेैंँ]+)ा", r"\1", out)
    out = re.sub("([ंँ])़", r"़\1", out)                      # nukta typed after the anusvara ("छोडं़े" = छोड़ें)
    # ि is typed before its consonant cluster: move it after
    out = re.sub(I_MARK + "(" + _CLUSTER + ")", lambda m: m.group(1) + "ि", out)
    out = out.replace(I_MARK, "ि")
    # the reph is typed after its syllable: move र् before the cluster
    out = re.sub("(" + _CLUSTER + f")([{MATRA}]*)" + REPH, lambda m: "र्" + m.group(1) + m.group(2), out)
    out = out.replace(REPH, "र्")
    out = re.sub("([ंँ])([ािीुूृेैोौॉ])", r"\2\1", out)    # anusvara typed before the vowel sign ("मंे" = में)
    out = out.replace("ाॅ", "ॉ")                             # ा + ॅ = ॉ ("माॅड्यूल" = मॉड्यूल)
    out = out.replace("ाे", "ो").replace("ाै", "ौ")           # ा + े = ो ("काे" = को)
    out = re.sub(r"इर्(?=[\s.,;:!?।)]|$)", "ई", out)            # ई split across font runs ("दिखाइर्" = दिखाई)
    out = re.sub("(?<=[ािीुूृेैोौंँ])ः(?=\s|$)", ":", out)    # visarga key used as a colon ("सीखेंगेः")
    for wrong, right in WORD_FIXES.items():
        out = re.sub(rf"(?<![ऀ-ॿ]){re.escape(wrong)}(?![ऀ-ॿ])", right, out)
    return out


# Typing slips in the original PDFs (the printed word looks right but is typed in the wrong order), fixed as
# whole words. Confirmed by Dr. Garima's review of the sample pages (2026-12-08) unless marked otherwise.
WORD_FIXES = {
    "संबधं": "संबंध",   # "lac/ak"
    "विशषे": "विशेष",   # "fo'k\"sk"; same slip, found by search (not on the reviewed pages)
    # found by the automatic check after the review (2026-12-08), read in context; not reviewed by Dr. Garima
    "मौजदूा": "मौजूदा", "तैार": "तौर", "ठीेक": "ठीक", "भीे": "भी", "काी": "की", "क्योिंंक": "क्योंकि",
    "स्क्ैलेटल": "स्केलेटल", "एएनएम्": "एएनएम",
    # English typed in the Hindi font: the PDF shows English letters, the text holds Hindi ones
    "छब्क्": "NCD", "डप्": "MI", "(थ्ंबपंस कतववचपदहद्ध": "(Facial drooping)",
}


def unknown_chars(text: str) -> dict:
    """Non-ASCII characters left after conversion that are not Devanagari (likely missing from MAP)."""
    counts = {}
    for ch in convert(text):
        if ord(ch) > 127 and not ("ऀ" <= ch <= "ॿ") and ch not in "‘’“”—–…•·₹":
            counts[ch] = counts.get(ch, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


SUSPICIOUS = re.compile(
    rf"(?:^|\s)[{MATRA}्]"          # a word starting with a vowel sign or halant
    rf"|्[{MATRA}]|ि्"                # a vowel sign right after a halant, or a halant after ि
    r"|आै|आे|एे"                     # a vowel letter followed by a vowel sign (औ / ओ / ऐ split in two)
    rf"|[{MATRA}]{{2,}}"             # two vowel signs in a row (except ं after a sign, checked below)
    r"|्(?=\s|$)"                    # halant at the end of a word
)


def suspicious_words(text: str) -> list[str]:
    """Words whose letter order is impossible in Hindi: likely conversion errors, shown to the reviewer."""
    bad = []
    for w in convert(text).split():
        core = w.strip(".,;:!?()[]{}'\"‘’“”।-")
        if not core or not re.search("[ऀ-ॿ]", core):
            continue
        cleaned = re.sub("[ािीुूृॅेैॉोौ][ंँ]", "", core.replace("़", ""))  # sign + anusvara, nukta are fine
        if SUSPICIOUS.search(" " + cleaned):
            bad.append(core)
    return bad


if __name__ == "__main__":  # quick self-test on words checked by hand
    tests = {
        "LokLF; izksRlkgu": "स्वास्थ्य प्रोत्साहन",
        "xSj lapkjh jksxksa ds dkjd": "गैर संचारी रोगों के कारक",
        "vLoLFk vkgkj D;k gS\\": "अस्वस्थ आहार क्या है?",
        "fiNys dqN o\"kksaZ esa": "पिछले कुछ वर्षों में",
        "jgu&lgu": "रहन-सहन",
        "nw/k] ngh] iuhj": "दूध, दही, पनीर",
        "{ks=ksa": "क्षेत्रों",
        "fLFkfr": "स्थिति",
        "mPp jDrpki": "उच्च रक्तचाप",
        "Fks": "थे", "Fkks": "थो", "jksx": "रोग", "=k": "त्रा", "ns'k": "देश", "dk;ZØe": "कार्यक्रम",
        "e/kqesg": "मधुमेह",
        "dksbZ": "कोई", "jäpki": "रक्तचाप", "dk;ks±": "कार्यों", "xq.koŸkk": "गुणवत्ता", "vk’kk": "आशा",
        "dk s": "को", "lh[ksaxs%": "सीखेंगे:", "nq%[k": "दुःख", "esa": "में", "eas": "में", "ekWM~;wy": "मॉड्यूल", "tux.kuk": "जनगणना",
        # Dr. Garima's corrections (review of the sample pages, 2026-12-08)
        "vk Sj": "और", "vkSj": "और", ", slk": "ऐसा", ",sls": "ऐसे", "/wky": "धूल",
        "NksMa+sA": "छोड़ें।", "lac/ak": "संबंध", "fLFfkr": "स्थिति", "fo'k\"sk": "विशेष",
        # remaining slips found by the automatic check (2026-12-08)
        "b±V": "ईंट", "b±/ku": "ईंधन", "of`)": "वृद्धि", "ekStnwk": "मौजूदा", "D;ksafad": "क्योंकि",
        "NCD": "NCD", "dkjd": "कारक",
    }
    ok = 0
    for src, want in tests.items():
        got = convert(src)
        ok += got == want
        print(("OK  " if got == want else "BAD ") + f"{src!r:32} -> {got}   (want {want})")
    print(f"{ok}/{len(tests)} correct")
