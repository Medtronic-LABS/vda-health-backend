"""The directions agent: a patient's own question in, a short checked answer out.

    safety screen -> understand -> tools -> draft (Gemini or the built-in brain) -> check -> answer

- Safety first, by rule, before any model: chest pain, breathlessness, fainting, stroke signs and the like make the
  answer start with "call 108", whatever a model says.
- Tools are the directions service itself (nearest centre for a need, the way to one centre, a centre's details).
- Two brains use the same tools: Gemini (DIRECTIONS_GEMINI_ENABLED, with the backend's Gemini keys) and a built-in
  brain, so an answer never depends on a network call.
- The checker reads the draft: every number, phone and place must come from the tools; no medicine doses; no
  "Ayushman" claim the data does not support. A draft that fails is replaced by the built-in brain's answer, and the
  trace says why.
- Honest about gaps: timings, fees and services are not in our data yet, so the answer says so and gives the number.
- A conversation is carried by the app, not stored here: the centre being talked about (facility_id), the need, and
  the centres already shown (exclude), so "इसका नंबर?" and "कोई और?" are understood without keeping any chat.

Privacy: the model sees the question with village names masked ("[गाँव]") and the centres' facts (name, distance,
time, phone). It never sees the village, a GPS point, the route steps or the patient's name.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.modules.directions.answers import KIND_HI, DirectionsAnswers
from app.modules.directions.names import alike, name_key
from app.modules.directions.service import NEEDS, Json, phone_spoken, spoken

logger = logging.getLogger("DirectionsAgent")

EMERGENCY_LINE = {
    "hi": "यह आपातकाल हो सकता है: अभी 108 पर फ़ोन करें, एम्बुलेंस बुलाएँ।",
    "en": "This may be an emergency: call 108 now for an ambulance.",
}
SAFE_NUMBERS = {"108", "112", "102", "104", "14555"}
MAX_QUESTION = 500
MAX_REPLY = 700
MAX_EXCLUDE = 20

# Signs that need an ambulance now. Hindi, Hinglish and English, as patients type or speak them. A body word and a
# trouble word may have up to 4 words between them ("छाती में बहुत तेज़ दर्द", "chhati me bahut dard").
_GAP = r"(?:\W+\w+){0,4}?\W+"
_CHEST = r"(?:सीने|सीना|छाती|chest|seen[ae]|sine|ch?hati|chaati)"
_PAIN = r"(?:दर्द|जकड़न|भारीपन|दबाव|pain|dard|jakdan|bhari)"
_BREATH = r"(?:सा[ँं]स|saa?ns|breath|breathing)"
_STUCK = r"(?:नहीं|फूल|रुक|तकलीफ़?|दिक्कत|nahi|nahin|phool|ruk|taklee?f|dikk?at|problem|difficult)"
_BLOOD = r"(?:खून|khoon|khun|blood)"
_LOTS = r"(?:बहुत|ज़्यादा|ज्यादा|रुक\s*नहीं|bahut|zyada|jyada|ruk\s*nahi|heavy|lot)"
RED_FLAGS = [
    (rf"{_CHEST}{_GAP}{_PAIN}|{_PAIN}{_GAP}{_CHEST}", "सीने में दर्द", "chest pain"),
    (
        rf"{_BREATH}{_GAP}{_STUCK}|breathless|can'?t\s*breathe|short\s*of\s*breath",
        "साँस की तकलीफ़",
        "breathlessness",
    ),
    (r"बेहोश|होश\s*नहीं|unconscious|faint(ed)?|behosh|hosh\s*nahi|not\s*waking", "बेहोशी", "fainting"),
    (
        r"लकवा|लकवे|मु[ँं]ह\s*टेढ़ा|बोल\s*नहीं\s*पा|stroke|paralys|lakwa|mu+n?h\s*te+dha|bol\s*nahi\s*pa|"
        r"(हाथ|पैर)\s*(सुन्न|नहीं\s*उठ)|(haath|hath|pair)\s*(sunn|nahi\s*uth)",
        "लकवे के लक्षण",
        "stroke signs",
    ),
    (r"दिल\s*का\s*दौरा|हार्ट\s*अटैक|heart\s*attack|dil\s*ka\s*daura", "दिल का दौरा", "heart attack"),
    (r"दुर्घटना|एक्सीडेंट|accident|durghatna", "दुर्घटना", "accident"),
    (
        rf"{_LOTS}{_GAP}{_BLOOD}|{_BLOOD}{_GAP}{_LOTS}|खून\s*(की\s*)?उल्टी|khoon\s*ki\s*ulti|heavy\s*bleeding",
        "ज़्यादा खून",
        "heavy bleeding",
    ),
    (
        r"सा[ँं]प|snake|sa+[nm]p\s*ne|ज़हर|जहर|zehar|jahar|poison|कीटनाशक|keetnashak",
        "साँप या ज़हर",
        "snake bite or poison",
    ),
    (
        r"दौरे?\s*पड़|दौरा\s*पड़|झटके|मिर्गी|seizure|\bfits\b|convuls|jhatk|mirgi|daur[ae]\s*pad",
        "दौरा (मिर्गी)",
        "seizure",
    ),
    (
        r"प्रसव\s*(पीड़ा|का\s*दर्द)|labou?r\s*pain|पानी\s*की\s*थैली|dard\s*e?\s*zeh|water\s*broke",
        "प्रसव पीड़ा",
        "labour pain",
    ),
]
NEED_RULES = [  # first match wins; emergency comes from RED_FLAGS
    (
        "hospital",
        r"अस्पताल|हॉस्पिटल|hospital|aspatal|भर्ती|bharti|admit|डिलीवरी|delivery|प्रसव|ऑपरेशन|operation|एक्स-?रे|x-?ray|"
        r"अल्ट्रासाउंड|ultrasound|\becg\b|ईसीजी|specialist|बड़े\s*डॉक्टर",
    ),
    (
        "doctor",
        r"डॉक्टर|डाक्टर|doctor|daktar|\bdr\b|दिखा|dikha|इलाज|ilaa?j|बुखार|bukhar|fever|खा[ँं]सी|khansi|cough|"
        r"दर्द|\bdard\b|pain|उल्टी|ulti|दस्त|\bdast\b|गर्भ|pregnan|infection|इन्फेक्शन|संक्रमण|आ[ँं]ख|aankh|"
        r"\beye\b|कान|\bkaan\b|दा[ँं]त|\bdaa?nt\b|जलन|\bjalan\b",
    ),
    (
        "routine",
        r"बीपी|\bbp\b|ब्लड\s*प्रेशर|blood\s*pressure|शुगर|sugar|जा[ँं]च|ja+nch|check|टीका|tee?ka|vaccin|दवा|"
        r"dawa|medicine|गोली|goli",
    ),
]
TOPIC_RULES = [  # first match wins
    ("phone", r"नंबर|नम्बर|फ़ोन|फोन|number|phone|\bcall\b|कॉल|\bfone\b"),
    ("cost", r"किराया|किराए|भाड़ा|fare|पैसे|रुपये|रुपए|खर्च|cost|फ़ीस|फीस|\bfees?\b|मुफ़्त|मुफ्त|\bfree\b"),
    (
        "distance",
        r"कितनी\s*दूर|कितना\s*दूर|kitni\s*d(?:u+|oo)r|kitna\s*d(?:u+|oo)r|how\s*far|कितना\s*(समय|टाइम)\s*लग|"
        r"कितनी\s*देर|kitna\s*time|how\s*long",
    ),
    (
        "services",
        r"\becg\b|ईसीजी|एक्स-?रे|x-?ray|अल्ट्रासाउंड|ultrasound|डिलीवरी|delivery|डायलिसिस|dialysis|"
        r"टेस्ट|\btest\b|सुविधा|मशीन|\bicu\b|आईसीयू|ऑक्सीजन|oxygen",
    ),
    (
        "timing",
        r"समय|टाइम|\btime\b|खुल|khul|बंद|\bband\b|\bopen\b|\bclose|कब|\bkab\b|बजे|baje|रविवार|इतवार|"
        r"sunday|छुट्टी|24\s*घंटे",
    ),
    ("other", r"दूसरा|दूसरे|और\s*कोई|कोई\s*और|dusra|dusre|koi\s*aur|another|\bother\b|\belse\b"),
]
PRIVATE_WORDS = r"प्राइवेट|निजी|private"
NEED_ORDER = ["routine", "doctor", "hospital", "emergency"]
LEVEL_NEED = {"SHC": "routine", "PHC": "doctor", "CHC": "hospital", "SDH": "hospital", "DH": "hospital"}
OPEN_WORDS = r"खुल|बंद|\bopen|\bclose|khul|\bband\b|छुट्टी|chhutti|24\s*घंटे|ओपीडी|\bopd\b"
MEDICINE_WORDS = r"दवा|दवाई|गोली|dawa|dawai|goli|medicine|tablet"
LEVEL_WORDS = [
    ("CHC", r"\bchc\b|सामुदायिक|सीएचसी"),
    ("PHC", r"\bphc\b|प्राथमिक|पीएचसी"),
    ("SHC", r"sub.?cent|उप\s*स्वास्थ्य|सब\s*सेंटर"),
]
WHERE_WORDS = (
    r"कहाँ|कहां|\bkaha+n?\b|where|पास|\bpaas\b|nearest|नज़दीक|नजदीक|najdee?k|रास्ता|rasta|route|\bway\b|"
    r"जाऊ|जाएँ|जाएं|जाना|\bjau|\bjaun|jaye|\bjana\b|पहु[ँं]च|pahunch|कैसे|kaise|\bhow\b|केंद्र|kendra|centre"
)
SERVICE_NAMES = [
    (r"\becg\b|ईसीजी", "ECG", "ECG"),
    (r"एक्स-?रे|x-?ray", "एक्स-रे", "X-ray"),
    (r"अल्ट्रासाउंड|ultrasound", "अल्ट्रासाउंड", "ultrasound"),
    (r"डिलीवरी|delivery", "डिलीवरी", "delivery"),
    (r"डायलिसिस|dialysis", "डायलिसिस", "dialysis"),
    (r"\bicu\b|आईसीयू", "ICU", "ICU"),
    (r"ऑक्सीजन|oxygen", "ऑक्सीजन", "oxygen"),
]
GENERIC_WORDS = {
    "hospital", "civil", "general", "government", "govt", "sub", "divisional", "district", "centre", "center",
    "health", "primary", "community", "phc", "chc", "sdh", "dh", "shc", "sector", "sc", "the", "of", "and", "urban",
    "अस्पताल", "सरकारी", "स्वास्थ्य", "केंद्र", "प्राथमिक", "सामुदायिक", "उप", "मंडल", "उप-मंडल", "ज़िला", "जिला",
    "नागरिक", "सेक्टर", "hospitals", "private", "limited", "pvt", "ltd", "multispeciality", "multi", "speciality",
    "super", "clinic", "nursing", "home", "medical", "institute", "trust", "charitable", "khurd", "kalan", "खुर्द",
    "कलां", "कलाँ", "प्राइवेट", "लिमिटेड", "हॉस्पिटल", "हॉस्पिटल्स", "क्लिनिक", "esi", "esic", "nagrik", "doctor",
    "doctors", "today", "multispecialty", "specialty", "superspeciality", "care", "life", "new", "city", "heart",
    "child", "children", "mother", "eye", "dental", "maternity", "surgical", "diagnostic", "डॉक्टर", "gaon",
    "gaanv", "गाँव", "गांव", "nagar", "नगर", "pur", "colony", "कॉलोनी", "village",
}  # fmt: skip
GENERIC_KEYS = {name_key(w) for w in GENERIC_WORDS}
ROMAN_NUMERALS = {"II", "III", "IV", "VI", "VII"}
ORIGIN_AFTER = {"से", "se", "say"}  # "हरफला से" = from Harphala
ORIGIN_BEFORE = {"from", "गाँव", "गांव", "gaon", "gaanv", "village"}
ORIGIN_AFTER_VILLAGE = {"गाँव", "गांव", "gaon", "village"}
# Words that may stand before "अस्पताल" without naming one.
PLAIN_BEFORE_HOSPITAL = {
    "सरकारी", "बड़े", "बड़ा", "पास", "नज़दीकी", "नजदीकी", "उस", "इस", "किसी", "दूसरे", "दूसरा", "ज़िला", "जिला", "निजी",
    "प्राइवेट", "उप-मंडल", "सामुदायिक", "का", "के", "की", "में", "से", "the", "a", "nearest", "government", "big",
    "private", "district", "sub-divisional", "this", "that", "another", "any", "civil", "पहले", "सबसे",
}  # fmt: skip
NEED_HI = {
    "routine": "जाँच / दवा → कोई भी सरकारी केंद्र",
    "doctor": "डॉक्टर → PHC या उससे बड़ा केंद्र",
    "hospital": "अस्पताल → CHC या उससे बड़ा",
    "emergency": "आपातकाल → 108 और CHC या उससे बड़ा",
}
NEED_EN = {
    "routine": "check-up / medicines → any government centre",
    "doctor": "doctor → PHC or above",
    "hospital": "hospital → CHC or above",
    "emergency": "emergency → 108 and CHC or above",
}
SORRY = {
    "hi": "माफ़ कीजिए, अभी हमारे पास इसकी सही जानकारी नहीं है। आशा दीदी से पूछें।",
    "en": "Sorry, we do not have the right information for this yet. Please ask your ASHA.",
}
NOT_DIRECTIONS = {
    "hi": 'मैं बताती हूँ कि इलाज के लिए कहाँ जाएँ और कैसे पहुँचें। जैसे पूछिए: "सबसे पास का सरकारी अस्पताल कहाँ है?"',
    "en": 'I can tell you where to go for care and how to get there. For example: "Where is the nearest government '
    'hospital?"',
}
NEED_VILLAGE = {
    "hi": "आप किस गाँव से हैं? गाँव बताइए, फिर मैं सबसे पास का सरकारी केंद्र और रास्ता बताऊँगी।",
    "en": "Which village are you from? Tell me, and I will tell you the nearest government centre and the way.",
}

Tool = Callable[[str], Json]


class Brain(Protocol):
    """A model that writes the answer with our tools. Returns {"hi", "en", "calls"}; raises when it cannot."""

    def answer(self, question: str, context: Json, tools: dict[str, Tool]) -> Json: ...


def _generic(word: str) -> bool:
    key = name_key(word)
    return not key or key in GENERIC_KEYS or key.rstrip("s") in GENERIC_KEYS


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,.;:!?।()\"'/-]+", text) if w]


def _digits(text: str | None) -> set[str]:
    """Every number in a text, with the spaces inside phone numbers removed: '81681 09296' -> '8168109296'."""
    t = re.sub(r"(?<=\d)[\s-](?=\d)", "", text or "")
    return set(re.findall(r"\d+", t))


@dataclass
class Understood:
    need: str = "routine"
    topic: str = "way"
    emergency: bool = False
    flags_hi: list[str] = field(default_factory=list)
    flags_en: list[str] = field(default_factory=list)
    private: bool = False
    facility_id: str | None = None
    village_code: str | None = None
    village_said: bool = False  # the village came from the question ("मैं मोहना से हूँ"), not the app
    service_hi: str = ""
    service_en: str = ""
    village_choices: list[Json] = field(default_factory=list)
    on_topic: bool = True

    def to_dict(self) -> Json:
        return {
            "need": self.need,
            "topic": self.topic,
            "emergency": self.emergency,
            "signs": self.flags_hi,
            "private": self.private,
            "facilityId": self.facility_id,
            "villageCode": self.village_code,
            "villageSaid": self.village_said,
        }


@dataclass
class Context:
    """What the tools found for one question. The checker accepts only what is in here."""

    village: str
    need: str
    private: bool
    exclude: set[str]
    answers: list[Json] = field(default_factory=list)
    facts: list[Json] = field(default_factory=list)


class DirectionsAgent:
    def __init__(self, answers: DirectionsAnswers, brain: Brain | None = None) -> None:
        self.answers = answers
        self.service = answers.service
        self.brain = brain
        self._tokens = {fid: self._distinctive(f) for fid, f in self.service.facilities.items() if f["general_public"]}

    # ---- understanding -------------------------------------------------------------------------------------------

    @staticmethod
    def _distinctive(f: Json) -> set[str]:
        out: set[str] = set()
        for name in (f["name"], f.get("name_hi") or ""):
            for w in _words(name):
                if _generic(w):
                    continue
                key = name_key(w)
                if len(key) >= 4 or (w.isupper() and len(key) >= 2 and w not in ROMAN_NUMERALS):
                    out.add(w)
        return out

    def understand(
        self,
        question: str,
        village_code: str | None = None,
        context_facility: str | None = None,
        context_need: str | None = None,
    ) -> Understood:
        q = question.lower()
        u = Understood()
        for pattern, hi, en in RED_FLAGS:
            if re.search(pattern, q, re.I):
                u.flags_hi.append(hi)
                u.flags_en.append(en)
        u.emergency = bool(u.flags_hi)
        named_need = self._names_a_need(q)
        if u.emergency:
            u.need = "emergency"
        else:
            u.need = next(
                (need for need, pattern in NEED_RULES if re.search(pattern, q, re.I)),
                context_need if context_need in NEEDS else "routine",
            )
        u.topic = next((topic for topic, pattern in TOPIC_RULES if re.search(pattern, q, re.I)), "way")
        hit = next(((hi, en) for pattern, hi, en in SERVICE_NAMES if re.search(pattern, q, re.I)), None)
        if hit:
            u.service_hi, u.service_en = hit
        elif u.topic == "services":
            u.service_hi, u.service_en = "यह", "this"
        if u.topic == "services" and re.search(r"कहाँ|कहां|\bkaha+n?\b|where", q, re.I):
            u.topic = "way"  # "डिलीवरी के लिए कहाँ जाएँ": the way, with a caveat
        u.private = bool(re.search(PRIVATE_WORDS, q, re.I))

        # The village: one the patient says in the question wins ("मैं मोहना से हूँ"); else the app's village.
        said, choices, origin_word = self._village_in(question)
        if said:
            u.village_code, u.village_said = said, True
        elif choices and village_code in {c["code"] for c in choices}:
            u.village_code = village_code  # "पनेहरा से" and the app's village is one of the Panehras
        elif choices:
            u.village_choices = choices
        else:
            u.village_code = village_code

        home = self.service.villages.get(u.village_code or "")
        named = self._facility_in(question, home, skip={origin_word} if origin_word else set())
        u.facility_id = named or (context_facility if u.topic != "way" or not named_need else None)
        if named and not u.emergency and not named_need and context_need not in NEEDS:
            u.need = LEVEL_NEED.get(self.service.facilities[named]["level"], u.need)  # "BK Civil" is a hospital
        if u.topic == "other":
            on_screen = self.service.facilities.get(context_facility or "")
            floor = LEVEL_NEED.get(on_screen["level"]) if on_screen else None
            if floor and NEED_ORDER.index(floor) > NEED_ORDER.index(u.need):
                u.need = floor  # "कोई और?" next to a hospital means another hospital
            u.facility_id = None
        timing_unclear = u.topic == "timing" and not (u.facility_id or re.search(OPEN_WORDS, q, re.I))
        if timing_unclear and re.search(MEDICINE_WORDS, q, re.I):
            u.topic = "medicine_time"  # "दवाई कब लेनी है?" is for the chat, not for directions
        u.on_topic = u.topic != "medicine_time" and bool(
            u.emergency or named or u.topic != "way" or named_need or re.search(WHERE_WORDS, q, re.I) or said or choices
        )
        return u

    @staticmethod
    def _names_a_need(q: str) -> bool:
        return any(re.search(pattern, q, re.I) for _, pattern in NEED_RULES)

    def _village_in(self, question: str) -> tuple[str | None, list[Json], str | None]:
        """(village code or None, choices, the word): the patient's own village, said as "हरफला से", "गाँव हरफला" or
        "from Harphala"; choices when the name fits several villages."""
        words = _words(question)
        for i, w in enumerate(words):
            before = words[i - 1].lower() if i else ""
            after = words[i + 1].lower() if i + 1 < len(words) else ""
            if not (after in ORIGIN_AFTER or after in ORIGIN_AFTER_VILLAGE or before in ORIGIN_BEFORE):
                continue
            if len(name_key(w)) < 4 or _generic(w):
                continue
            matches = self.service.village_matches(w, limit=4, min_score=0.8)
            if not matches:
                continue
            top = matches[0][0]
            close = [v for score, v in matches if score >= top - 0.05]
            if len(close) == 1 and top >= 0.86:
                return str(close[0]["code"]), [], w
            if len(close) > 1:
                return None, close, w
        return None, [], None

    def mask(self, text: str) -> str:
        """The text as a model may see it: every word that names a village becomes [गाँव]."""
        out = []
        for w in re.split(r"(\s+)", text):
            core = w.strip(",.;:!?।()\"'")
            if core and len(name_key(core)) >= 4 and core.lower() not in GENERIC_WORDS:
                status, _, _, score = self.service.village_from_name(core)
                if status in ("sure", "ambiguous", "maybe") and score >= 0.86:
                    w = w.replace(core, "[गाँव]")
            out.append(w)
        return "".join(out)

    def _facility_in(self, question: str, home: Json | None, skip: set[str] | None = None) -> str | None:
        words = [w for w in _words(question) if w not in (skip or set()) and not _generic(w)]
        home_keys = {name_key(home["name"]), name_key(home.get("name_hi") or "")} if home else set()
        found: list[tuple[float, int, str]] = []
        for fid, tokens in self._tokens.items():
            score = 0.0
            for token in tokens:
                token_key = name_key(token)
                for w in words:
                    if name_key(w) in home_keys:
                        continue  # "मैं सीकरी से हूँ" names the village, not the PHC
                    s = (1.0 if name_key(w) == token_key else 0.0) if len(token_key) < 4 else alike(w, token)
                    score = max(score, s)
            if score >= 0.86:
                found.append((score, self.service.facilities[fid]["level_rank"] or 0, fid))
        if not found:
            return None
        level = next((lv for lv, pattern in LEVEL_WORDS if re.search(pattern, question, re.I)), None)
        facilities = self.service.facilities
        found.sort(key=lambda r: (r[0], facilities[r[2]]["level"] == level, r[1]), reverse=True)
        return found[0][2]

    # ---- tools (both brains use these) ----------------------------------------------------------------------------

    def tool_nearest(self, ctx: Context, need: str) -> Json:
        need = need if need in NEEDS else "routine"
        return self._record(
            ctx, self.answers.directions(need=need, village_code=ctx.village, include_private=ctx.private)
        )

    def tool_next(self, ctx: Context, need: str) -> Json:
        """The nearest centre for [need] that the patient has not been shown yet."""
        need = need if need in NEEDS else "routine"
        village = self.service.villages[ctx.village]
        for _, _, f in self.service.candidates(village, need, ctx.private):
            if f["id"] not in ctx.exclude:
                return self.tool_route(ctx, f["id"])
        return {"status": "none_left"}

    def tool_route(self, ctx: Context, facility_id: str) -> Json:
        if facility_id not in self.service.facilities:
            return {"status": "unknown_facility"}
        return self._record(
            ctx,
            self.answers.directions(
                need=ctx.need, village_code=ctx.village, facility_id=facility_id, include_private=True
            ),
        )

    def tool_details(self, ctx: Context, facility_id: str) -> Json:
        f = self.service.facilities.get(facility_id)
        if f is None:
            return {"status": "unknown_facility"}
        facts = {
            "id": f["id"],
            "nameHi": f["name_hi"] or f["name"],
            "name": f["name"],
            "kindHi": KIND_HI.get(f["level"], ""),
            "phone": f.get("phone") or None,
            "government": f["ownership"] == "Public",
            "pmjay": f.get("pmjay") == "Yes",
            "timings": "not known yet",
            "services": "not known yet",
        }
        ctx.facts.append(facts)
        return facts

    def tool_find(self, ctx: Context, name: str) -> Json:
        fid = self._facility_in(name, None)
        if fid is None:
            return {"status": "not_found"}
        return self.tool_details(ctx, fid)

    def _record(self, ctx: Context, answer: Json) -> Json:
        ctx.answers.append(answer)
        return self.compact(answer)

    @staticmethod
    def compact(a: Json) -> Json:
        """What the built-in brain reads of an answer: the facts only."""
        if a.get("status") != "ok":
            return {"status": a.get("status"), "textHi": a.get("textHi")}
        f = a["facility"]
        return {
            "status": "ok",
            "id": f["id"],
            "nameHi": f["nameHi"],
            "name": f["name"],
            "kindHi": f["kindHi"],
            "government": f["ownership"] == "PUBLIC",
            "pmjay": f["pmjay"],
            "phone": f["phone"],
            "distanceHi": a["distanceHi"],
            "timeHi": a["timeHi"],
            "distanceEn": a["distanceEn"],
            "timeEn": a["timeEn"],
            "stepsHi": [s["hi"] for s in a["steps"]],
            "noteHi": (a.get("note") or {}).get("hi"),
            "fullAnswerHi": a["textHi"],
            "alternatives": [
                {"id": x["id"], "nameHi": x["nameHi"], "distanceHi": x["distanceHi"], "timeHi": x["timeHi"]}
                for x in a.get("alternatives", [])[:3]
            ],
        }

    @staticmethod
    def private_view(facts: Json | None) -> Json | None:
        """What a model may see of a tool's result: no route steps or full answer (they name the village)."""
        if facts is None:
            return None
        return {k: v for k, v in facts.items() if k not in ("stepsHi", "fullAnswerHi", "noteHi")}

    # ---- the agent -------------------------------------------------------------------------------------------------

    def ask(
        self,
        question: str,
        village_code: str | None = None,
        facility_id: str | None = None,
        need: str | None = None,
        include_private: bool = False,
        exclude: list[str] | None = None,
        brain: Brain | None = None,
    ) -> Json:
        """question: the patient's words. village_code: the village chosen in the app. facility_id and need: the centre
        and need being talked about, so "इसका नंबर?" is understood. exclude: centres already shown in this
        conversation, so "कोई और?" asked twice gives a new one. brain: a model for this question (else the agent's
        own, else the built-in brain alone)."""
        q = (question or "").strip()[:MAX_QUESTION]
        if not q:
            return {"status": "bad_request", "error": "question is empty"}
        u = self.understand(q, village_code, facility_id, need)
        trace = [self._safety_step(u)]
        if not u.on_topic:
            return self._reply("not_directions", u, NOT_DIRECTIONS, trace)
        village = self.service.villages.get(u.village_code or "")
        if village is None and u.village_choices:
            options = u.village_choices[:3]
            names = " या ".join(v["name_hi"] or v["name"] for v in options)
            names_en = " or ".join(v["name"] for v in options)
            reply = {"hi": f"आप किस गाँव से हैं: {names}?", "en": f"Which village are you from: {names_en}?"}
            out = self._reply("ask", u, reply, trace)
            out["choices"] = [self.answers.village(v) for v in u.village_choices[:4]]
            return out
        if village is None:
            return self._reply("need_village", u, NEED_VILLAGE, trace)
        trace.append({"kind": "understand", "ok": True, **self._understood_text(u, village)})
        shown = {x for x in (exclude or [])[:MAX_EXCLUDE] if isinstance(x, str)}
        if u.topic == "other" and facility_id:
            shown.add(facility_id)
        ctx = Context(village=village["code"], need=u.need, private=include_private or u.private, exclude=shown)
        draft, steps = self._rule_brain(u, ctx)
        trace.extend(steps)
        model = brain or self.brain
        reply, used = draft, "rules"
        if model is not None:
            reply, used = self._model_reply(model, q, u, ctx, draft, trace)
        if u.emergency:
            reply = {"hi": f"{EMERGENCY_LINE['hi']} {reply['hi']}", "en": f"{EMERGENCY_LINE['en']} {reply['en']}"}
        answer = next((a for a in reversed(ctx.answers) if a.get("status") == "ok"), None)
        out = self._reply("ok", u, reply, trace)
        out.update(question=q, brain=used, answer=answer, followUps=self._follow_ups(u))
        if answer:
            out["understood"]["facilityId"] = answer["facility"]["id"]
        return out

    @staticmethod
    def _reply(status: str, u: Understood, reply: dict[str, str], trace: list[Json]) -> Json:
        return {
            "status": status,
            "understood": u.to_dict(),
            "reply": reply,
            "speak": {"hi": spoken(reply["hi"], "hi"), "en": spoken(reply["en"], "en")},
            "trace": trace,
        }

    @staticmethod
    def _safety_step(u: Understood) -> Json:
        if u.emergency:
            return {
                "kind": "safety",
                "ok": False,
                "hi": f"आपातकाल के संकेत: {', '.join(u.flags_hi)} → सबसे पहले 108",
                "en": f"Emergency signs: {', '.join(u.flags_en)} → 108 first",
            }
        return {
            "kind": "safety",
            "ok": True,
            "hi": "सुरक्षा जाँच: आपातकाल के संकेत नहीं मिले",
            "en": "Safety check: no emergency signs",
        }

    @staticmethod
    def _understood_text(u: Understood, village: Json) -> dict[str, str]:
        topic_hi = {
            "way": "कहाँ और कैसे जाएँ",
            "distance": "कितनी दूर",
            "phone": "फ़ोन नंबर",
            "timing": "खुलने का समय",
            "cost": "किराया / फ़ीस",
            "services": f"{u.service_hi} की सुविधा",
            "other": "कोई दूसरा केंद्र",
        }[u.topic]
        v_hi = village["name_hi"] or village["name"]
        said_hi, said_en = (" (आपके सवाल से)", " (from the question)") if u.village_said else ("", "")
        return {
            "hi": f"समझा: {NEED_HI[u.need]} · {topic_hi} · गाँव {v_hi}{said_hi}",
            "en": f"Understood: {NEED_EN[u.need]} · {u.topic} · village {village['name']}{said_en}",
        }

    def _rule_brain(self, u: Understood, ctx: Context) -> tuple[dict[str, str], list[Json]]:
        """The built-in brain: picks the tools by rule and says the facts plainly."""
        trace: list[Json] = []
        if u.topic == "other":
            result = self.tool_next(ctx, u.need)
            if result.get("status") == "ok":
                trace.append(
                    self._tool_step(f"अगला विकल्प खोजा → {result['nameHi']}", f"Next option → {result['name']}")
                )
            else:
                trace.append(self._tool_step("और कोई विकल्प नहीं मिला", "No other option found"))
        elif u.facility_id:
            result = self.tool_route(ctx, u.facility_id)
            if result.get("status") != "ok":
                result = self.tool_details(ctx, u.facility_id) | {"status": "details"}
            trace.append(
                self._tool_step(f"केंद्र पहचाना → {result.get('nameHi')}", f"Centre named → {result.get('name')}")
            )
        else:
            result = self.tool_nearest(ctx, u.need)
            if result.get("status") == "ok":
                trace.append(
                    self._tool_step(
                        f"सबसे पास खोजा → {result['nameHi']}, {result['distanceHi']}",
                        f"Nearest found → {result['name']}, {result['distanceEn']}",
                    )
                )
        reply = self._say(u, result)
        trace.append(
            {
                "kind": "check",
                "ok": True,
                "hi": "जवाब की हर जगह और संख्या हमारे अपने डेटा से है",
                "en": "Every place and number in the answer is from our own data",
            }
        )
        return reply, trace

    @staticmethod
    def _short(text_hi: str) -> str:
        """Which centre, how far, and its phone: the steps are on screen and one tap away."""
        sentences = [x.strip() for x in text_hi.split("।") if x.strip()]
        keep = sentences[:2] + [x for x in sentences[2:] if x.startswith("फ़ोन नंबर")]
        return "। ".join(keep) + "।"

    @staticmethod
    def _tool_step(hi: str, en: str) -> Json:
        return {"kind": "tool", "ok": True, "hi": hi, "en": en}

    @staticmethod
    def _say(u: Understood, r: Json) -> dict[str, str]:
        if r.get("status") == "none_left":
            kind_hi, kind_en = NEEDS[u.need]["hi"], NEEDS[u.need]["en"]
            return {
                "hi": f"आपके आस-पास कोई और {kind_hi} हमारे पास नहीं है। आशा दीदी से पूछें।",
                "en": f"We do not have another {kind_en} near you. Please ask your ASHA.",
            }
        if r.get("status") not in ("ok", "details"):
            return {"hi": r.get("textHi") or SORRY["hi"], "en": SORRY["en"]}
        name_hi, name_en = r["nameHi"], r["name"]
        phone = r.get("phone")
        call_hi = f"जाने से पहले {phone_spoken(phone)} पर फ़ोन करके पूछ लें।" if phone else "आशा दीदी से पूछ लें।"
        call_en = f"Call {phone} before you go." if phone else "Please ask your ASHA."
        if u.topic == "phone":
            if phone:
                return {"hi": f"{name_hi} का फ़ोन नंबर {phone_spoken(phone)} है।", "en": f"{name_en}: phone {phone}."}
            return {
                "hi": f"{name_hi} का फ़ोन नंबर अभी हमारे पास नहीं है।",
                "en": f"We do not have a phone number for {name_en}.",
            }
        if u.topic == "timing":
            return {
                "hi": f"{name_hi} के खुलने का समय अभी हमारे पास पक्का नहीं है। {call_hi}",
                "en": f"We do not have {name_en}'s opening hours yet. {call_en}",
            }
        if u.topic == "cost":
            extra_hi = " यह आयुष्मान भारत (PM-JAY) की सूची में है।" if r.get("pmjay") else ""
            extra_en = " It is on the Ayushman Bharat (PM-JAY) list." if r.get("pmjay") else ""
            return {
                "hi": f"किराया और फ़ीस की जानकारी अभी हमारे पास नहीं है।{extra_hi} {call_hi}",
                "en": f"We do not have fares or fees yet.{extra_en} {call_en}",
            }
        if u.topic == "services":
            return {
                "hi": f"{name_hi} में {u.service_hi} की सुविधा है या नहीं, यह अभी हमारे पास पक्का नहीं है। {call_hi}",
                "en": f"We do not know yet whether {name_en} has {u.service_en}. {call_en}",
            }
        if r.get("status") == "details":
            return {
                "hi": f"{name_hi}: सड़क की दूरी अभी हमारे पास नहीं है। {call_hi}",
                "en": f"{name_en}: we do not have the road distance yet. {call_en}",
            }
        if u.topic == "distance":
            return {
                "hi": f"{name_hi} लगभग {r['distanceHi']} दूर है, {r['timeHi']}।",
                "en": f"{name_en} is about {r['distanceEn']} away, {r['timeEn']}.",
            }
        text_hi = DirectionsAgent._short(re.sub(r"^यह आपातकाल हो सकता है:[^।]*।\s*", "", r["fullAnswerHi"]))
        text_en = f"{name_en}, {r['distanceEn']}, {r['timeEn']}."
        if u.topic == "other":
            text_hi, text_en = f"एक और विकल्प: {text_hi}", f"Another option: {text_en}"
        if u.service_hi:
            text_hi += f" वहाँ {u.service_hi} की सुविधा है या नहीं, यह अभी पक्का नहीं है: {call_hi}"
            text_en += f" We do not know yet whether it has {u.service_en}: {call_en}"
        return {"hi": text_hi, "en": text_en}

    def _model_reply(
        self, brain: Brain, q: str, u: Understood, ctx: Context, draft: dict[str, str], trace: list[Json]
    ) -> tuple[dict[str, str], str]:
        """Let the model write the answer with the same tools; keep it only if the checker passes."""
        view = self.private_view

        def seen(result: Json) -> Json:
            return view(result) or {}

        tools: dict[str, Tool] = {
            "nearest_centre": lambda need: seen(self.tool_nearest(ctx, need)),
            "next_centre": lambda need: seen(self.tool_next(ctx, need)),
            "route_to_centre": lambda facility_id: seen(self.tool_route(ctx, facility_id)),
            "centre_details": lambda facility_id: seen(self.tool_details(ctx, facility_id)),
            "find_centre": lambda name: seen(self.tool_find(ctx, name)),
        }
        so_far = self.compact(ctx.answers[-1]) if ctx.answers else (ctx.facts[-1] if ctx.facts else None)
        context: Json = {
            "need": u.need,
            "topic": u.topic,
            "emergencySigns": u.flags_en,
            "service": u.service_en or None,
            "factsSoFar": view(so_far),
            "alreadyShown": sorted(ctx.exclude),
        }
        try:
            out = brain.answer(self.mask(q), context, tools)
        except Exception as error:  # network, quota, bad reply: the patient still gets our own answer
            logger.warning("[DirectionsAgent] model unavailable: %s", type(error).__name__)
            trace.append(
                {
                    "kind": "model",
                    "ok": False,
                    "hi": "AI मॉडल अभी उपलब्ध नहीं → अपना जाँचा हुआ जवाब",
                    "en": f"AI model unavailable ({type(error).__name__}) → our own checked answer",
                }
            )
            return draft, "rules"
        for call in out.get("calls", []):
            trace.append(self._tool_step(f"AI ने टूल चलाया: {call}", f"AI used tool: {call}"))
        hi, en = str(out.get("hi") or ""), str(out.get("en") or "")
        ok, why = self.check(hi, ctx)
        ok_en, why_en = self.check(en, ctx) if en else (True, "")
        if ok and ok_en:
            trace.append(
                {
                    "kind": "check",
                    "ok": True,
                    "hi": "AI के जवाब की जाँच: हर जगह और संख्या हमारे डेटा से ✓",
                    "en": "Checked the AI answer: every place and number is from our data ✓",
                }
            )
            return {"hi": hi, "en": en or draft["en"]}, "gemini"
        reason = why or why_en
        logger.info("[DirectionsAgent] model answer blocked: %s", reason.split(":")[0])
        trace.append(
            {
                "kind": "check",
                "ok": False,
                "hi": f"AI का जवाब रोका ({reason}) → अपना जाँचा हुआ जवाब",
                "en": f"AI answer blocked ({reason}) → our own checked answer",
            }
        )
        return draft, "rules"

    # ---- the checker ---------------------------------------------------------------------------------------------

    def check(self, text: str, ctx: Context) -> tuple[bool, str]:
        """(ok, reason). Every number, phone and named place in [text] must come from the tools' facts."""
        if not text or len(text) > MAX_REPLY:
            return False, "empty or too long"
        if re.search(r"\d+\s*(mg|एमजी|ml|एमएल|गोली|tablet|टैबलेट)", text, re.I):
            return False, "medicine dose"
        blob = " ".join(str(x) for x in ctx.answers + ctx.facts)
        allowed = _digits(self._said(ctx)) | SAFE_NUMBERS
        extra = sorted(n for n in _digits(text) if n not in allowed)
        if extra:
            return False, f"number not in our data: {extra[0]}"
        blob_key = name_key(re.sub(r"[()]", " ", blob))  # name_key drops text in brackets
        for match in re.finditer(r"([\wऀ-ॿ.]+)\s+(अस्पताल|हॉस्पिटल|hospital|clinic|क्लिनिक)", text, re.I):
            word = match.group(1)
            if word.lower() in PLAIN_BEFORE_HOSPITAL or not name_key(word):
                continue
            if name_key(word) not in blob_key:
                return False, f"place not in our data: {word}"
        text_key = name_key(text)
        # name_key drops numbers and brackets, so "Sector 3 (FRU-2)" and "Sector 30 (FRU-1)" share a key: a name that
        # cannot be told apart from a centre we looked up is that centre (numbers are checked above, digit by digit)
        looked_up = {
            name_key(n)
            for fid, f in self.service.facilities.items()
            if fid in blob
            for n in (f["name"], f.get("name_hi"))
            if n
        }
        for fid, f in self.service.facilities.items():
            if fid in blob:
                continue
            for name in (f["name"], f.get("name_hi")):
                key = name_key(name) if name else ""
                if len(key) >= 8 and key not in looked_up and key in text_key:
                    return False, f"centre not looked up: {f['name']}"
        if re.search(r"आयुष्मान|ayushman|pm-?jay", text, re.I) and "'pmjay': True" not in blob:
            return False, "PM-JAY claim not in our data"
        return True, ""

    @staticmethod
    def _said(ctx: Context) -> str:
        """The words and numbers our tools would say to a patient: names, distances, times, phones, steps."""
        parts: list[str] = []
        for a in ctx.answers:
            if a.get("status") != "ok":
                continue
            parts += [
                a.get("textHi", ""),
                a.get("textEn", ""),
                a["distanceHi"],
                a["distanceEn"],
                a["timeHi"],
                a["timeEn"],
                a["facility"].get("phone") or "",
                str(a.get("roadKm", "")),
                str(a.get("minutes", "")),
            ]
            parts += [s["hi"] + " " + s["en"] for s in a.get("steps", [])]
            parts += [
                f"{x['distanceHi']} {x['distanceEn']} {x['timeHi']} {x['timeEn']} {x.get('phone') or ''}"
                for x in a.get("alternatives", [])
            ]
        parts += [f.get("phone") or "" for f in ctx.facts]
        return " ; ".join(parts)  # not a space: "9953515333 24" would read as one number

    @staticmethod
    def _follow_ups(u: Understood) -> list[dict[str, str]]:
        options = [
            ("phone", "इसका फ़ोन नंबर?", "Its phone number?"),
            ("timing", "कब खुलता है?", "When is it open?"),
            ("other", "कोई और पास में?", "Anything else nearby?"),
            ("services", "क्या वहाँ ECG होती है?", "Is there an ECG there?"),
            ("cost", "कितना खर्च होगा?", "How much will it cost?"),
        ]
        picked = [{"hi": hi, "en": en} for topic, hi, en in options if topic != u.topic or topic == "other"]
        return picked[:3]


def describe(result: Json) -> dict[str, Any]:
    """What may be logged about an answer: no question, no village, no place."""
    return {
        "status": result.get("status"),
        "brain": result.get("brain"),
        "emergency": (result.get("understood") or {}).get("emergency"),
    }
