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
import math
import re
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.modules.directions.answers import KIND_HI, DirectionsAnswers
from app.modules.directions.names import alike, name_key
from app.modules.directions.service import NEEDS, SOS, Json, phone_spoken, spoken

logger = logging.getLogger("DirectionsAgent")

EMERGENCY_LINE = {lang: text.strip() for lang, text in SOS.items()}
SAFE_NUMBERS = {"108", "112", "102", "104", "14555"}
MAX_QUESTION = 500
MAX_REPLY = 700
MAX_EXCLUDE = 20
# The patient never waits on the model: after this many seconds in all (one answer can take several model calls,
# each with its own GEMINI_TIMEOUT_MS), our own checked answer is shown.
MODEL_DEADLINE_S = 12.0
_MODEL_CALLS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="directions-model")
# The second safety check (Gemini: "is this an emergency now?") runs beside the answer, in its own threads so it never
# waits behind an answer. It can only ADD 108; past the deadline, or on any error, the rules' check stands alone.
SAFETY_DEADLINE_S = 6.0
_SAFETY_CALLS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="directions-safety")

# Signs that need an ambulance now. Hindi, Hinglish and English, as patients type or speak them. Every pattern is
# matched against a plain copy of the question (_plain): no nukta or chandrabindu (most people type "तेज", not "तेज़"),
# English words that speech-to-text writes in Devanagari turned back into English ("चेस्ट में पेन" -> "chest में pain"),
# and typed shortcuts spelt out ("nhi" -> "nahi"). A body word and a trouble word may have up to 4 words between them
# ("छाती में बहुत तेज़ दर्द"); words are counted by spaces, as a Hindi vowel sign is not a word break.
_SEP = r"[\s,.;:!?।|/()\-]"
_GAP = rf"(?:{_SEP}+[^\s,.;:!?।|/()\-]+){{0,4}}?{_SEP}+"
_CHEST = r"(?:सीने|सीना|छाती|chest|seen[ae]|sine|ch?hati|chaati)"
_PAIN = r"(?:दर्द|जकड़न|भारीपन|दबाव|pain|dard|jakdan|jakad\w*|bhaa?ri|dabh?a+v|pressure|tight\w*)"
_BREATH = r"(?:सा[ँं]स|सास(?=\s+(?:लेने|ले|नहीं|फूल|रुक))|saa?ns|saas(?=\s+(?:lene|le|nahi|phool|ruk))|breath\w*)"
_STUCK = r"(?:नहीं|फूल|रुक|तकलीफ़?|दिक्कत|परेशानी|nahi|phool|ruk|takl[iea]+f|dikk?at|pareshani|problem|difficult|trouble)"
_BLOOD = r"(?:खून|khoon|khun|blood|bleed\w*)"
_LOTS = r"(?:बहुत|ज़्यादा|ज्यादा|रुक\s*नहीं|नहीं\s*रुक|bahut|zyada|jyada|ruk\s*nahi|nahi\s*ruk|heavy|lot|won'?t\s*stop)"
_SWEAT = (
    r"(?:पसीना|पसीने|घबराहट|जी\s*मिचला|उल्टी|pa?see?n\w*|ghabrah\w*|ji\s*mich\w*|\bulti\b|sweat\w*|nause\w*|"
    r"vomit\w*)"
)
_RADIATE = (
    r"(?:जबड़े|जबड़ा|गर्दन|कंधे|कंधा|बा[ँं]ह|बाज़ू|बाजू|हाथ|पीठ|कमर|\bjabd\w*|\bgardan\b|\bkandh\w*|\bba+n?h\b|"
    r"\bbaa?[jz]u\b|\bhaa?th\b|\bpeeth\b|\bkamar\b|\bjaw\b|\bneck\b|\bshoulders?\b|\barms?\b|\bback\b)"
)
_LEFT = r"(?:बा[ँं]ए|बाएं|बाये|बायें|\bbaa?ye\w*|\bleft)"
_ARM = r"(?:हाथ|बा[ँं]ह|बाज़ू|बाजू|कंधे|\barm|\bhaa?th|\bbaa?[jz]u|\bshoulder)"
_EYE = r"(?:आ[ँं]ख|नज़र|नजर|\baa?n?kh\w*|\beyes?\b|\bnazar\b|\bvision\b|\bsight\b)"
_DIM = (
    r"(?:दिख\S*\s+(?:\S+\s+){0,2}?(?:नहीं|नही|बंद)|(?:नहीं|नही)\s*दिख|अ[ंँ]धेरा|धु[ंँ]धला|धु[ंँ]धली|"
    r"\bdikh\w*\s+(?:\w+\s+){0,2}?(?:nahi|band)\b|\bnahi\s*dikh|\bandhera\b|\bdhu+n?dh?l\w*|\bblur\w*|\bdim\w*|\bloss\b|"
    r"\blost\b|\bgone\b)"
)
_HEADACHE = r"(?:सिरदर्द|सरदर्द|सि?र\s*दर्द|सिर\s*(?:में|मे)\s*दर्द|headache|\bsi?a?r\s*(?:me\s*|mein\s*)?dard)"
# Dr. Garima's sign is a *sudden* severe headache (Q53); "bahut tez sir dard" alone is not an emergency (the client's
# own replay set marks it as a health question), so it goes to a doctor.
_SUDDEN = r"(?:अचानक|एकदम|\bachanak\b|\bekdam\b|sudden\w*)"
RED_FLAGS = [
    (rf"{_CHEST}{_GAP}{_PAIN}|{_PAIN}{_GAP}{_CHEST}", "सीने में दर्द", "chest pain"),
    (
        rf"{_BREATH}{_GAP}{_STUCK}|(?:तकलीफ़?|दिक्कत|परेशानी|taklee?f|dikk?at|difficult\w*|trouble|problem)"
        rf"(?:\s+(?:in|with|में|me|mein))?\s+{_BREATH}|दम\s*घुट|\bd[au]m\s*ghut|breathless|can'?t\s*breathe|"
        r"cannot\s*breathe|short(?:ness)?\s*of\s*breath|gasp\w*|chok(?:e|ing)|suffocat\w*|"
        r"सा[ँं]स\s*(?:बहुत\s*)?(?:धीरे|धीमी|रुक)|\bsaa?ns\s*(?:bahut\s*)?(?:dheere|dhire|dhimi|ruk)",
        "साँस की तकलीफ़",
        "breathlessness",
    ),
    (
        r"बेहोश|होश\s*(?:में\s*)?नहीं|होश\s*खो|unconscious|faint(ed)?|behosh|hosh\s*(?:me|mein|main|mai)?\s*nahi|not\s*waking|"
        r"won'?t\s*wake|passed\s*out|collaps|not\s*respond\w*|unresponsive|respon\w*\W+(?:नहीं|nahi)|"
        r"(?:उठ|जाग)\s*(?:ही\s*)?नहीं\s*रह|\b(?:uth|jaag)\s*(?:hi\s*)?nahi\s*rah|"
        r"आ[ँं]ख\s*(?:ही\s*)?नहीं\s*खोल|\baa?[nk]kh\s*(?:hi\s*)?(?:nahi|nhi)\s*khol",
        "बेहोशी",
        "fainting",
    ),
    (
        r"मु[ँं]ह\s*टेढ़ा|चेहरा\s*(?:एक\s*तरफ़?\s*)?(?:टेढ़ा|सुन्न|लटक)|बोल\s*नहीं\s*पा|बात\s*नहीं\s*कर\s*पा|"
        r"बोलने\s*में\s*(?:दिक्कत|तकलीफ़?|परेशानी)|(?:ज़|ज)ुबान\s*(?:लड़खड़ा|अटक)|आवाज़?\s*(?:बंद|नहीं\s*निकल)|"
        r"(?:हाथ|पैर|बाज़ू)\S*\s+(?:\S+\s+){0,2}?(?:सुन्न|नहीं\s*उठ|उठ\s*नहीं|काम\s*नहीं\s*कर|हिल\s*नहीं)|"
        r"(?:एक|\bek|\bone)\s*(?:तरफ़?|साइड|taraf\w*|side)\W+(?:\S+\s+){0,4}?"
        r"(?:कमज़ोरी|कमजोरी|सुन्न|काम\s*नहीं|लटक|kamzori|kamjori|sunn|kaam\s*nahi|latak|weak|numb)|"
        r"mu+n?h\s*te+dha|chehra\s*(?:ek\s*taraf\s*)?(?:te+dha|sunn|latak)|bol\s*nahi\s*pa|baat\s*nahi\s*kar\s*pa|"
        r"bolne\s*(?:me|mein)\s*(?:dikk?at|taklee?f|pareshani)|[jz]uba+n\s*(?:ladkhada|atak)|"
        r"\b(?:haath|hath|pair|arms?|legs?)\b\s+(?:\S+\s+){0,3}?(?:sunn|nahi\s*uth|uth\s*nahi|kaam\s*nahi\s*kar|numb)|"
        r"face\s*(?:is\s*)?(?:\S+\s+){0,2}?(?:droop\w*|numb|crooked|टेढ़ा|te+dha|लटक|latak)|slurr|can'?t\s*speak|"
        r"cannot\s*speak|unable\s*to\s*speak|loss\s*of\s*speech|speech\s+(?:\S+\s+){0,2}?(?:बंद|band|gone|lost|slurr\w*)|"
        r"one\s*side\W+(?:\w+\W+){0,3}?(?:weak|numb)|(?:weak|numb)\w*\s*(?:on\s*)?one\s*side|"
        r"can'?t\s*move\s*(?:his|her|my|the)?\s*(?:left|right)?\s*(?:side|arm|leg|hand)",
        "लकवे के लक्षण",
        "stroke signs",
    ),
    (
        rf"{_EYE}{_GAP}{_DIM}|{_DIM}{_GAP}{_EYE}|vision\s*loss|अ[ंँ]धेरा\s*छा|"
        rf"{_SUDDEN}\W+(?:\S+\s+){{0,3}}?(?:can'?t\s*see|cannot\s*see|दिख(?:ना|ाई)?\s*(?:नहीं|बंद)|dikh(?:na|ai)?\s*(?:nahi|band))|"
        r"(?:can'?t|cannot)\s*see\s*sudden\w*|sudden\w*\s*blind",
        "अचानक दिखना बंद या धुंधला",
        "sudden loss of vision",
    ),
    (
        r"चक्कर\s*(?:आ|खा)|सिर\s*घूम|लड़खड़ा|संतुलन|अचानक\s*गिर|\bchakk?ar\s*(?:a|kha)|\bsir\s*ghoom|\bladkhad|\bdizz|"
        r"\bgiddy|giddiness|vertigo|unsteady|lost\s*(?:my\s*|his\s*|her\s*)?balance|"
        r"balance\W+(?:\S+\s+){0,2}?(?:नहीं|nahi|not|lost|खो)|\bachanak\s*gir|sudden\w*\s*fell|fell\s*(?:down\s*)?sudden\w*",
        "चक्कर या अचानक गिरना",
        "dizziness or a sudden fall",
    ),
    (
        rf"(?s)(?=.*{_SUDDEN})(?=.*(?:{_HEADACHE}|सिर{_GAP}दर्द|\b(?:sir|sar|head)\b{_GAP}(?:dard|pain|ache)))|"
        r"worst\s*headache|सबसे\s*(?:तेज़?|बुरा)\s*(?:सिर\s*)?(?:दर्द|सिरदर्द)|sabse\s*(?:tez|bura)\s*(?:sir|sar)?\s*dard",
        "अचानक तेज़ सिरदर्द",
        "sudden severe headache",
    ),
    (
        rf"(?s)(?=.*(?:{_RADIATE}{_GAP}{_PAIN}|{_PAIN}{_GAP}{_RADIATE}))(?=.*{_SWEAT})|"
        rf"{_LEFT}\W+{_ARM}\S*{_GAP}{_PAIN}|{_PAIN}{_GAP}{_LEFT}\W+{_ARM}",
        "दिल के दौरे जैसा दर्द",
        "heart attack type pain",
    ),
    (
        r"दुर्घटना|एक्सीडेंट|accident|durghatna|hit\s*by\s*(?:a\s*)?(?:bike|car|truck|bus|tractor|vehicle)|"
        r"टक्कर\s*(?:मार|लग)|takkar\s*(?:maar|lag)|knocked\s*down",
        "दुर्घटना",
        "accident",
    ),
    (
        rf"(?:{_LOTS}{_GAP}{_BLOOD}|{_BLOOD}{_GAP}{_LOTS})(?!{_SEP}*(?:की|का|ki|ka)?{_SEP}*(?:कमी|kami))|"
        r"खून\s*(?:की\s*)?उल्टी|khoon\s*ki\s*ulti|heavy\s*bleeding|"
        r"bleed\w*\s*(?:won'?t|will\s*not|does\s*not|doesn'?t|is\s*not|not)\s*stop",
        "ज़्यादा खून",
        "heavy bleeding",
    ),
    (
        r"सा[ँं]प|snake|\bsa(?:a+[nm]?|[nm])p\b|ज़हर|जहर|\bze+h[ae]r|\bza+h[ae]r|\bja+h[ae]r|poison|कीटनाशक|"
        r"\bk[ie]+t\w{0,2}nash?ak|pesticide|insecticide|"
        r"कीड़े?\s*मार(?:ने)?\s*की\s*दवा|chuh[ae]\s*maar|चूहे\s*मार|overdose",
        "साँप या ज़हर",
        "snake bite or poison",
    ),
    (  # "बच्ची बहुत जल गई है", "jal gaya", "tezaab": not "सीने में जलन" (heartburn) or "burning urine"
        r"(?:बहुत|पूरा|पूरी|हाथ|पैर|पेट|चेहरा|मुँह|मुंह|बच्च|बेटा|बेटी|शरीर|बदन)\S*\s+(?:\S+\s+){0,3}?जल\s*(?:गया|गई|गयी|गए)|जल\s*(?:गया|गई|गयी|गए)\s+(?:है|हैं)?\s*"
        r"(?:\S+\s+){0,3}?(?:बहुत|पूरा|पूरी)|आग\s*(?:से|में)?\s*(?:\S+\s+){0,2}?(?:जल|झुलस)|झुलस|तेज़ाब|तेजाब|"
        r"\bburn(?:s|t|ed)?\b|(?:haa?th|pair|pet|chehr|mu[nh]|bah?ut|pura|poora|puri|bacch|bachch|bet[ai]|badan|sharir)\w*"
        r"\s+(?:\S+\s+){0,3}?jal\s*ga(?:ya|yi|i|ye)\b|\bjal\s*ga(?:ya|yi|i|ye)\s+(?:\S+\s+){0,3}?(?:bah?ut|pura|poora|puri)\b|jhulas|tezaa?b|\bacid\b(?!\w*ity)|गरम\s*पानी\s*गिर|garam\s*paani\s*gir",
        "जलना",
        "burns",
    ),
    (  # a person in water ("तालाब में गिर गया"), not a phone in a bucket
        r"डूब|\bdoo?b\s*(?:gay|gai|rah|ne|ja)|\bdrown|(?:तालाब|नहर|कु[एआ][ँं]?|कुएं|जोहड़|पोखर)\S*\s*में\s*गिर|"
        r"\b(?:tala+b|nahar|kua|kue|kuye|kuen|johad|pokhar)\s*(?:me|mein|main)\s*gir|"
        r"fell\s*(?:in|into)\s*(?:the\s*|a\s*)?(?:water|pond|canal|well|river)",
        "डूबना",
        "drowning",
    ),
    (
        r"करंट\s*लग|\bcurrent\s*lag|bijli\s*(?:ka\s*)?(?:jhatka|current|shock)|बिजली\s*(?:का\s*)?(?:झटका|करंट)|"
        r"electric\s*shock|electrocut",
        "बिजली का झटका",
        "electric shock",
    ),
    (
        r"(?:छत|पेड़|पेड|सीढ़ी|ऊँचाई|ऊंचाई|दीवार)\s*से\s*गिर|\b(?:chhat|chat|ped|pedh|seedhi|sidhi|uchai|unchai|deewar|diwar)\s*"
        r"se\s*gir|fell\s*(?:off|from)\s*(?:the\s*|a\s*)?(?:roof|tree|ladder|height|wall)",
        "ऊँचाई से गिरना",
        "fall from a height",
    ),
    (
        r"(?<!दिल\sका\s)दौरे?\s*पड़|(?<!दिल\sका\s)दौरा\s*पड़|झटके|मिर्गी|seizure|\bfits\b|convuls|jhatk|mirgi|"
        r"(?<!dil\ska\s)daur[ae]\s*pad",
        "दौरा (मिर्गी)",
        "seizure",
    ),
    (
        r"प्रसव\s*(पीड़ा|का\s*दर्द)|labou?r\s*pain|पानी\s*की\s*थैली|dard\s*e?\s*zeh|water\s*broke",
        "प्रसव पीड़ा",
        "labour pain",
    ),
]
# A disease named without a sign of it now ("heart attack ka ilaj kahan hota hai?") gets the nearest hospital, not 108;
# only "it is happening" makes it an emergency (Dr. Garima, Q50). "Last year" or "2 saal pehle" is not happening now.
DISEASE_NAMES = [
    (r"दिल\s*का\s*दौरा|हार्ट\s*अटैक|heart\s*attack|dil\s*ka\s*daura|cardiac\s*arrest", "दिल का दौरा", "heart attack"),
    (r"लकवा|लकवे|स्ट्रोक|\bstroke\b|paralys|\blakw?a\b", "लकवा", "stroke"),
]
HAPPENING_NOW = (
    r"आया|आई|आए|आ\s*गया|हो\s*गया|हो\s*गई|हुआ|पड़ा|पड़ी|पड़े|पड़\s*गया|मार\s*गया|अभी|अचानक|"
    r"\baa?ya\b|\baa?yi\b|\baa?ye\b|\baa?\s*gaya\b|\bho\s*gay[ai]\b|\bhua\b|\bpad[aie]\b|\bpad\s*gaya\b|\bmaar\s*gaya\b|"
    r"\babhi\b|\bachanak\b|is\s*having|having\s*a|\bhad\s*a\b|right\s*now|just\s*now"
)
RIGHT_NOW = r"अभी|अचानक|एकदम|\babhi\b|\bachanak\b|\bekdam\b|sudden\w*|right\s*now|just\s*now|\d+\s*(?:मिनट|min)"
LONG_AGO = (
    r"(?:पिछले|पिछली|\blast|\bpichh?l[ei])\s*(?:साल|वर्ष|महीने|हफ़्ते|year|month|week|saal|mahine|hafte)|"
    r"(?:\d+|एक|दो|तीन|चार|पांच|कुछ|\bek|\bdo|\bteen|\bchaa?r|\bpaa?nch|\bkuch|\ba|\bfew|\bsome|\btwo|\bthree)\s*"
    r"(?:साल|वर्ष|महीने|हफ़्ते|saal|mahine|hafte|years?|months?|weeks?)\s*(?:पहले|pehle|ago|back)|\bin\s*(?:19|20)\d\d\b"
)
# Signs that come and go ("चलने पर साँस फूल जाती है", "पैर सुन्न हो जाता है बैठने से") are for a doctor, not 108, unless
# the patient says it is happening now or suddenly.
COMES_AND_GOES = (
    r"हो\s*जात[ाीे]|जात[ाीे]\s*है|रहत[ाीे]\s*है|\bho\s*jaa?t[aie]\b|\bjaa?t[aie]\s*h|\breh?t[aie]\s*h|whenever|"
    r"every\s*(?:day|time)|when\s*(?:i|he|she)\s*walks?|while\s*walking|on\s*walking|चलने\s*(?:पर|से)|chalne\s*(?:par|se)|"
    r"सीढ़ी|seedhi|stairs|बार\s*बार|baar\s*baar"
)
SIGNS_THAT_COME_AND_GO = {"breathlessness", "stroke signs", "sudden loss of vision", "dizziness or a sudden fall"}
# "PM-JAY में एक्सीडेंट का इलाज मुफ़्त है?" asks about cover, not about an accident now.
SCHEME_WORDS = (
    r"pm-?jay|आयुष्मान|ayushman|कार्ड|\bcard\b|मुफ़्त|मुफ्त|\bmuft\b|\bfree\b|बीमा|\bbima\b|insurance|claim|योजना|yojana|scheme"
)
# The ASHA NCD module: a random blood sugar over 140 mg/dl goes to the medical officer, and under 70 is low sugar.
_SUGAR = r"(?:शुगर|शूगर|ग्लूकोज़?|sugar|glucose)"
SUGAR_OUT_OF_RANGE = (
    rf"{_SUGAR}{_GAP}(?:ज़्यादा|ज्यादा|बढ़|हाई|कम|लो(?=\s*(?:है|हो|हुई|हुआ|आई|आया))|\bhigh\b|\blow\b|\bzyada\b|\bjyada\b|"
    r"\bbadh\w*|\bkam\b)|"
    rf"(?:ज़्यादा|ज्यादा|बढ़ी|हाई|कम|लो|\bhigh\b|\blow\b|\bzyada\b|\bjyada\b|\bbadhi\b|\bkam\b){_GAP}{_SUGAR}|"
    r"hypo|hyper"
)


def _fold(text: str) -> str:
    """Hindi as most people type it on a phone: no nukta, and chandrabindu written as anusvara."""
    return unicodedata.normalize("NFD", text).replace("़", "").replace("ँ", "ं")


# English words as speech-to-text writes them in Devanagari (Sarvam saaras:v3, tested 15 Dec 2026).
_SPOKEN_ENGLISH = {
    "चेस्ट": "chest",
    "पेन": "pain",
    "प्रेशर": "pressure",
    "ब्रीदिंग": "breathing",
    "ब्रीद": "breathe",
    "ब्रेथ": "breath",
    "शॉर्टनेस": "shortness",
    "शार्टनेस": "shortness",
    "ऑफ़": "of",
    "प्रॉब्लम": "problem",
    "प्राब्लम": "problem",
    "प्रोब्लम": "problem",
    "प्रॉब्लेम": "problem",
    "ट्रबल": "trouble",
    "अनकॉन्शियस": "unconscious",
    "अनकॉन्शस": "unconscious",
    "अनकांशियस": "unconscious",
    "कोलैप्स": "collapsed",
    "कोलेप्स": "collapsed",
    "रिस्पॉन्ड": "respond",
    "रिस्पांड": "respond",
    "रेस्पॉन्ड": "respond",
    "रिस्पॉन्स": "response",
    "रिस्पांस": "response",
    "पैरालिसिस": "paralysis",
    "पैरालाइसिस": "paralysis",
    "पेरालिसिस": "paralysis",
    "फेस": "face",
    "स्पीच": "speech",
    "साइड": "side",
    "लेफ्ट": "left",
    "राइट": "right",
    "आर्म": "arm",
    "हैंड": "hand",
    "लेग": "leg",
    "नंब": "numb",
    "नम्ब": "numb",
    "वीकनेस": "weakness",
    "विज़न": "vision",
    "ब्लर": "blur",
    "ब्लरी": "blurry",
    "ब्लड": "blood",
    "ब्लीडिंग": "bleeding",
    "डिज़ीनेस": "dizziness",
    "डिज़ी": "dizzy",
    "बैलेंस": "balance",
    "सीवियर": "severe",
    "सिवियर": "severe",
    "हेडेक": "headache",
    "हेडएक": "headache",
    "हेडऐक": "headache",
    "जॉ": "jaw",
    "नेक": "neck",
    "शोल्डर": "shoulder",
    "बैक": "back",
    "स्वेटिंग": "sweating",
    "स्वेट": "sweat",
    "वोमिटिंग": "vomiting",
    "नॉज़िया": "nausea",
    "स्नेक": "snake",
    "बाइट": "bite",
    "पॉइज़न": "poison",
    "पोइज़न": "poison",
    "पेस्टिसाइड": "pesticide",
    "फिट्स": "fits",
    "सीज़र": "seizure",
    "लेबर": "labour",
    "एक्सीडेंट": "accident",
    "हार्ट": "heart",
    "अटैक": "attack",
    "स्ट्रोक": "stroke",
    "शुगर": "sugar",
    "ग्लूकोज़": "glucose",
    "सडन": "sudden",
    "सडनली": "suddenly",
    "हाई": "high",
}
_SPOKEN = {_fold(k): v for k, v in _SPOKEN_ENGLISH.items()}
_SPOKEN_RE = re.compile(r"(?<![ऀ-ॿ])(" + "|".join(sorted(map(re.escape, _SPOKEN), key=len, reverse=True)) + r")(?![ऀ-ॿ])")
_TYPED = {
    "nhi": "nahi",
    "nahin": "nahi",
    "nahee": "nahi",
    "rha": "raha",
    "rhi": "rahi",
    "rhe": "rahe",
    "behos": "behosh",
}
_TYPED_RE = re.compile(r"\b(" + "|".join(_TYPED) + r")\b")


def _plain(question: str) -> str:
    """The question the safety rules read: folded Hindi, spoken English words in English, typed shortcuts spelt out."""
    text = _fold(question.lower())
    text = _SPOKEN_RE.sub(lambda m: _SPOKEN[m.group(1)], text)
    return _TYPED_RE.sub(lambda m: _TYPED[m.group(1)], text)


def _rule(pattern: str) -> re.Pattern[str]:
    return re.compile(_fold(pattern), re.I)


_RED_FLAGS = [(_rule(p), hi, en) for p, hi, en in RED_FLAGS]
_DISEASE_NAMES = [(_rule(p), hi, en) for p, hi, en in DISEASE_NAMES]
_HAPPENING_NOW, _RIGHT_NOW, _LONG_AGO = _rule(HAPPENING_NOW), _rule(RIGHT_NOW), _rule(LONG_AGO)
_COMES_AND_GOES, _SCHEME_WORDS = _rule(COMES_AND_GOES), _rule(SCHEME_WORDS)
_SUGAR_RE, _SUGAR_OUT_OF_RANGE = _rule(_SUGAR), _rule(SUGAR_OUT_OF_RANGE)

# Numbers as people say them ("शुगर साढ़े तीन सौ", "sugar do sau", "two fifty"): speech-to-text writes them in words.
_HINDI_0_TO_99 = [
    "शून्य",
    "एक",
    "दो",
    "तीन",
    "चार",
    "पांच",
    "छह",
    "सात",
    "आठ",
    "नौ",
    "दस",
    "ग्यारह",
    "बारह",
    "तेरह",
    "चौदह",
    "पंद्रह",
    "सोलह",
    "सत्रह",
    "अठारह",
    "उन्नीस",
    "बीस",
    "इक्कीस",
    "बाईस",
    "तेईस",
    "चौबीस",
    "पच्चीस",
    "छब्बीस",
    "सत्ताईस",
    "अट्ठाईस",
    "उनतीस",
    "तीस",
    "इकतीस",
    "बत्तीस",
    "तैंतीस",
    "चौंतीस",
    "पैंतीस",
    "छत्तीस",
    "सैंतीस",
    "अड़तीस",
    "उनतालीस",
    "चालीस",
    "इकतालीस",
    "बयालीस",
    "तैंतालीस",
    "चवालीस",
    "पैंतालीस",
    "छियालीस",
    "सैंतालीस",
    "अड़तालीस",
    "उनचास",
    "पचास",
    "इक्यावन",
    "बावन",
    "तिरपन",
    "चौवन",
    "पचपन",
    "छप्पन",
    "सत्तावन",
    "अट्ठावन",
    "उनसठ",
    "साठ",
    "इकसठ",
    "बासठ",
    "तिरसठ",
    "चौंसठ",
    "पैंसठ",
    "छियासठ",
    "सड़सठ",
    "अड़सठ",
    "उनहत्तर",
    "सत्तर",
    "इकहत्तर",
    "बहत्तर",
    "तिहत्तर",
    "चौहत्तर",
    "पचहत्तर",
    "छिहत्तर",
    "सतहत्तर",
    "अठहत्तर",
    "उन्यासी",
    "अस्सी",
    "इक्यासी",
    "बयासी",
    "तिरासी",
    "चौरासी",
    "पचासी",
    "छियासी",
    "सत्तासी",
    "अट्ठासी",
    "नवासी",
    "नब्बे",
    "इक्यानवे",
    "बानवे",
    "तिरानवे",
    "चौरानवे",
    "पंचानवे",
    "छियानवे",
    "सत्तानवे",
    "अट्ठानवे",
    "निन्यानवे",
]
_ENGLISH_0_TO_19 = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_NUMBER_WORDS: dict[str, float] = {
    **{_fold(w): n for n, w in enumerate(_HINDI_0_TO_99)},
    **{w: n for n, w in enumerate(_ENGLISH_0_TO_19)},
    **dict(
        zip(
            ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"],
            range(20, 100, 10),
            strict=True,
        )
    ),
    **{_fold(w): n for w, n in (("छः", 6), ("छे", 6), ("पन्द्रह", 15), ("अठ्ठाईस", 28), ("उन्नासी", 79))},
    **{
        "ek": 1,
        "do": 2,
        "teen": 3,
        "char": 4,
        "chaar": 4,
        "paanch": 5,
        "panch": 5,
        "chhe": 6,
        "saat": 7,
        "aath": 8,
        "nau": 9,
        "das": 10,
        "bees": 20,
        "tees": 30,
        "chalees": 40,
        "chalis": 40,
        "pachaas": 50,
        "pachas": 50,
        "pachpan": 55,
        "saath": 60,
        "sath": 60,
        "sattar": 70,
        "pachattar": 75,
        "pachhattar": 75,
        "assi": 80,
        "nabbe": 90,
    },
    **{_fold(w): v for w, v in (("डेढ़", 1.5), ("ढाई", 2.5))},
    "dedh": 1.5,
    "derh": 1.5,
    "dhai": 2.5,
    "dhaai": 2.5,
}
_PLUS = {
    _fold("साढ़े"): 0.5,
    "सवा": 0.25,
    "पौने": -0.25,
    "sadhe": 0.5,
    "saadhe": 0.5,
    "saade": 0.5,
    "sade": 0.5,
    "sawa": 0.25,
    "sava": 0.25,
    "paune": -0.25,
}
_HUNDRED = {"सौ", "sau", "hundred"}
_NOT_A_READING_AFTER = {"साल", "वर्ष", "saal", "sal", "year", "years", "yrs", "मिनट", "minute", "minutes", "min"}
_NOT_A_READING_BEFORE = {"उम्र", "umar", "umr", "age", "के", "की", "का", "ke", "ki", "ka"}  # "sugar ke saath" = with


def _readings(tokens: list[str]) -> list[float]:
    """Every number in the tokens, in digits or in Hindi, Hinglish or English words."""
    values: list[float] = []
    total, cur, plus = 0.0, None, 0.0

    def close() -> None:
        nonlocal total, cur, plus
        if total or cur is not None:
            values.append(total + (cur or 0))
        total, cur, plus = 0.0, None, 0.0

    for i, t in enumerate(tokens):
        before = tokens[i - 1] if i else ""
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if after in _NOT_A_READING_AFTER or before in _NOT_A_READING_BEFORE:
            close()
            continue
        if digits := re.match(r"\d{1,3}(?!\d)", t):
            close()
            values.append(float(digits.group()))
        elif t in _PLUS:
            plus = _PLUS[t]
        elif t in _HUNDRED:
            total += ((cur if cur is not None else 1) + plus) * 100
            cur, plus = None, 0.0
        elif t in _NUMBER_WORDS:
            v = _NUMBER_WORDS[t]
            if cur is not None and cur < 10 and v >= 10 and not total:
                total, cur = cur * 100, v  # "two fifty" = 250
            elif cur is not None and cur >= 20 and cur % 10 == 0 and v < 10:
                cur += v  # "fifty five"
            elif cur is not None:
                close()
                cur = v
            else:
                cur = v
        else:
            close()
    close()
    return values


NEED_RULES = [  # first match wins; emergency comes from RED_FLAGS
    (
        "hospital",
        r"\bchc\b|सीएचसी|सामुदायिक\s*स्वास्थ्य|community\s*health|"  # naming the level of centre sets the level of care
        r"अस्पताल|हॉस्पिटल|hospital|aspatal|भर्ती|bharti|admit|डिलीवरी|delivery|प्रसव|ऑपरेशन|operation|एक्स[\s-]?रे|x[\s-]?ray|"
        r"अल्ट्रासाउंड|ultrasound|\becg\b|ईसीजी|specialist|बड़े\s*डॉक्टर|"
        r"हड्डी\s*(?:\S+\s+){0,2}?टूट|टूटी\s*हड्डी|haddi\s*(?:\S+\s+){0,2}?t[uo]+t|fracture|फ्रैक्चर|फ्रेक्चर|"
        r"plaster|प्लास्टर",
    ),
    (
        "doctor",
        r"\bu?phc\b|पीएचसी|प्राथमिक\s*स्वास्थ्य|primary\s*health|"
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
PMJAY_WORDS = r"आयुष्मान|ayushman|aayushman|pm-?jay|पीएम-?जय|गोल्डन\s*कार्ड|golden\s*card"
TOPIC_RULES = [  # first match wins
    ("pmjay", PMJAY_WORDS),  # "क्या बत्रा अस्पताल में आयुष्मान कार्ड चलता है?" is about the official list
    ("phone", r"नंबर|नम्बर|फ़ोन|फोन|number|phone|\bcall\b|कॉल|\bfone\b"),
    (
        "cost",
        r"किराया|किराए|भाड़ा|fare|पैसे|रुपये|रुपए|खर्च|cost|फ़ीस|फीस|\bfees?\b|मुफ़्त|मुफ्त|\bfree\b|\bcharges?\b|"
        r"\bpaise\b|\bpaisa\b|\brupa?y|\bkharc?h|\bkiraya\b|\bmuft\b",
    ),
    (
        "distance",
        r"कितनी\s*दूर|कितना\s*दूर|kitni\s*d(?:u+|oo)r|kitna\s*d(?:u+|oo)r|how\s*far|कितना\s*(समय|टाइम)\s*लग|"
        r"कितनी\s*देर|kitna\s*time|how\s*long|कितने\s*(?:किलोमीटर|किमी|km)|kitne\s*(?:km|kilo\w*)|"
        r"how\s*many\s*(?:km|kilo\w*)",
    ),
    (
        "services",
        r"\becg\b|ईसीजी|एक्स[\s-]?रे|x[\s-]?ray|अल्ट्रासाउंड|ultrasound|डिलीवरी|delivery|डायलिसिस|dialysis|"
        r"टेस्ट|\btest\b|सुविधा|मशीन|\bicu\b|आईसीयू|ऑक्सीजन|oxygen",
    ),
    (
        "timing",
        r"समय|टाइम|\btime\b|खुल|khul|बंद|\bband\b|\bopen\b|\bclose[ds]?\b|कब|\bkab\b|बजे|baje|रविवार|इतवार|"
        r"sunday|छुट्टी|24\s*घंटे|रात\s*(?:को|में)|\braat\s*(?:ko|me|mein|mai)\b|\bat\s*night\b",
    ),
    (  # "ये सरकारी है या प्राइवेट?"
        "ownership",
        r"सरकारी\s*(?:है|हैं)?\s*(?:या|कि)\s*(?:प्राइवेट|निजी)|(?:प्राइवेट|निजी)\s*(?:है|हैं)?\s*(?:या|कि)\s*सरकारी|"
        r"sarkari\s*(?:h|hai|he)?\s*(?:ya|ki|or)\s*private|private\s*(?:h|hai|he)?\s*(?:ya|ki|or)\s*sarkari|"
        r"government\s*(?:or|ya)\s*private|private\s*(?:or|ya)\s*government|is\s*(?:it|this)\s*(?:a\s*)?(?:government|govt|private)",
    ),
    ("other", r"दूसरा|दूसरे|और\s*कोई|कोई\s*और|dusra|dusre|koi\s*aur|another|\bother\b|\belse\b"),
]
PRIVATE_WORDS = r"प्राइवेट|निजी|private"
ASK_WORDS = {
    "kya",
    "kaun",
    "kaunsa",
    "konsa",
    "which",
    "is",
    "does",
    "do",
    "क्या",
    "कौन",
    "कौनसा",
    "मेरा",
    "my",
    "इलाज",
    "ilaj",
    "वाले",
    "वाला",
    "wale",
    "wala",
    "मुफ़्त",
    "मुफ्त",
    "muft",
    "free",
    "पास",
    "paas",
    "के",
    "ke",
    "में",
    "mein",
    "me",
    "से",
    "se",
    "private",
    "प्राइवेट",
    "निजी",
    "sarkari",
    "सरकारी",
    "government",
    "card",
    "कार्ड",
    "ayushman",
    "आयुष्मान",
}
EYE_WORDS = r"eye|sight|आ[ँं]ख|नेत्र|aankh"
CARD_WORDS = (  # making, renewing or checking the card itself is for the chat, not a place to go
    r"बनवा|बनेगा|बनता|बनाना|बनाने|बनाएं|\bbanw?a|\bbane?ga|\bbanta|apply|आवेदन|registration|रजिस्ट्रेशन|पात्र|"
    r"eligib|e-?kyc|केवाईसी|download|डाउनलोड|status|स्टेटस|खो\s*गया|kho\s*gaya|renew"
)
CARE_WORDS = r"अस्पताल|हॉस्पिटल|hospital|aspatal|clinic|क्लिनिक|nursing|इलाज|ilaa?j|treatment|operation|ऑपरेशन"
LIST_WORDS = (
    r"कौन\s*-?\s*(?:से|सा|कौन)|\bk[ao]u?n\s*-?\s*(?:se|sa)\b|\bk[ao]u?nse\b|which|अस्पतालों|hospitals|बताइए|बताओ|बताएं|"
    r"\bbata[oiy]\w*|\blist\b|सूची\s*(?:दो|दें|बताओ)|मेरे\s*पास|\bmere\s*paas|near\s*me|आस\s*-?\s*पास|\baas\s*-?\s*paas"
)
PMJAY_LIST_DATE = {"hi": "3 अगस्त 2026", "en": "3 Aug 2026"}  # questionnaire Q44: the official district list
NEED_ORDER = ["routine", "doctor", "hospital", "emergency"]
LEVEL_NEED = {"SHC": "routine", "PHC": "doctor", "CHC": "hospital", "SDH": "hospital", "DH": "hospital"}
OPEN_WORDS = r"खुल|बंद|\bopen|\bclose|khul|\bband\b|छुट्टी|chhutti|24\s*घंटे|ओपीडी|\bopd\b"
MEDICINE_WORDS = r"दवा|दवाई|गोली|dawa|dawai|goli|medicine|tablet"
NO_CARD_WORDS = (
    r"(?:कार्ड|card)\s*(?:भी\s*)?(?:नहीं|नही|nahi|nahin|not)|(?:\bno|without|बिना|bina)\s+(?:\S+\s+)?(?:आयुष्मान|ayushman|card|कार्ड)|"
    r"(?:आयुष्मान|ayushman)\s*(?:\S+\s+){0,2}?(?:नहीं|nahi)\s*(?:है|बना|hai|h|bana)"
)
DOSE_WORDS = (  # "paracetamol kitni deni chahiye": a dose is for the doctor or the chat
    r"(?:दवा|दवाई|गोली|सिरप|पैरासिटामोल|dawa|dawai|goli|syrup|medicine|tablet|paracetamol|crocin|calpol|dolo)\w*\s+"
    r"(?:\S+\s+){0,3}?(?:कितनी|कितना|कितने|kitni|kitna|kitne|how\s*much|how\s*many|dose|खुराक|khurak)|"
    r"(?:कितनी|कितना|kitni|kitna|how\s*much)\s+(?:\S+\s+){0,2}?(?:दवा|दवाई|गोली|सिरप|dawa|dawai|goli|syrup|medicine|"
    r"tablet|paracetamol)|\bdose\b|\bdosage\b|खुराक|\bmg\b"
)
CHAT_WORDS = (
    r"(?:\bkha|खा)\s*(?:sakte|sakta|sakti|सकते|सकता|सकती)|खाना\s*चाहिए|\bkhana\s*chahiye|परहेज|\bparhe[zj]|\bdiet\b|"
    r"can\s*(?:i|he|she|we|they)\s*eat|what\s*to\s*eat|side\s*effect|साइड\s*इफ़?फ़?ेक्ट|"
    r"(?:दवा|दवाई|गोली|medicine|dawa|dawai|goli|tablet)\S*\s+(?:\S+\s+){0,2}?(?:की\s*|ki\s*)?(?:वजह|wajah|wajeh|कारण|karan)|"
    r"video\s*call|वीडियो\s*कॉल|online\s*(?:doctor|consult)|ऑनलाइन\s*डॉक्टर|teleconsult|e-?sanjeevani|ई-?संजीवनी"
)
BOOKING_WORDS = r"\bbook\w*|appointment|अपॉइंटमेंट|अपोइंटमेंट|अपॉइंटमेन्ट|बुक\s*कर|बुकिंग|\bslot\b|टोकन|\btoken\b"
GREETING_WORDS = {
    "namaste", "namaskar", "नमस्ते", "नमस्कार", "hello", "hi", "hii", "helo", "hey", "ji", "जी", "kaise", "kese", "ho",
    "aap", "कैसे", "हो", "आप", "kya", "क्या", "haal", "hal", "हाल", "hai", "है", "good", "morning", "evening",
    "राम", "ram", "sat", "sri", "akal", "how", "are", "you", "thank", "thanks", "dhanyavad", "धन्यवाद", "shukriya",
    "ok", "okay", "theek", "ठीक", "haan", "हाँ", "हां", "sab", "सब", "badhiya", "बढ़िया", "chal", "raha", "रहा",
}  # fmt: skip
# Asking ahead where to go in an emergency ("रात को इमरजेंसी हो जाए तो?"): the 24-hour hospital, and 108 is named
# "ambulance ka number", "एम्बुलेंस बुलानी है": 108 first, then the nearest hospital for emergencies (17 Dec: the
# reply gave a CHC's own number).
AMBULANCE_WORDS = r"\bamb[ua]l[ae]n[cs]e?\b|एम्बुलेंस|एंबुलेंस|ऐम्बुलेंस|एम्बुलैंस|एंबुलैंस"
# "district hospital", "ज़िला अस्पताल", "civil hospital": the district hospital itself, not the nearest CHC (17 Dec).
DISTRICT_WORDS = (
    r"district\s+(hospital|aspatal|hospit)|\b(zila|jila|zilla|jilla)\s+(aspatal|hospital|ka\s+aspatal)"
    r"|(ज़िला|जिला|ज़िले|जिले)\s*(का\s+)?(अस्पताल|हॉस्पिटल)|civil\s+(hospital|aspatal)|सिविल\s+(अस्पताल|हॉस्पिटल)"
)
PLAN_EMERGENCY_WORDS = (
    r"इमरजेंसी|इमर्जेंसी|एमरजेंसी|आपात|emergen\w*|emergancy|imergency|\b24\s*(?:घंटे|घण्टे|ghante|ghanta|hours?|hrs?)|"
    r"24\s*[x×]\s*7|24/7|चौबीस\s*घंटे|ट्रॉमा|trauma|casualty"
)
PLAN_EMERGENCY_LINE = {"hi": "आपात स्थिति में पहले 108 पर फ़ोन करें।", "en": "In an emergency, call 108 first."}
LEVEL_WORDS = [
    ("CHC", r"\bchc\b|सामुदायिक|सीएचसी"),
    ("PHC", r"\bphc\b|प्राथमिक|पीएचसी|डिस्पेंसरी|dispensar"),  # a government dispensary has a doctor
    ("SHC", r"sub.?cent|उप\s*स्वास्थ्य|सब\s*सेंटर"),
]
WHERE_WORDS = (
    r"कहाँ|कहां|\bkaha+n?\b|where|पास|\bpaas\b|nearest|\bnear\b|nearby|नज़दीक|नजदीक|najdee?k|रास्ता|rasta|route|\bway\b|"
    r"जाऊ|जाएँ|जाएं|जाना|\bjau|\bjaun|jaye|\bjana\b|पहु[ँं]च|pahunch|कैसे|kaise|\bhow\b|केंद्र|kendra|centre"
)
SERVICE_NAMES = [  # (words, Hindi, English, its id in services.json, or "" when Dr. Garima's list has no such service)
    (r"\becg\b|ईसीजी", "ECG", "ECG", "ecg"),
    (r"एक्स[\s-]?रे|x[\s-]?ray", "एक्स-रे", "X-ray", "xray"),
    (r"अल्ट्रासाउंड|ultra\s?sound|सोनोग्राफी|sonograph", "अल्ट्रासाउंड", "ultrasound", "ultrasound"),
    (r"\bmri\b|एमआरआई", "MRI", "MRI", "mri"),
    (r"सिजेरियन|c[\s-]?section|ca?esarean|ऑपरेशन\s+से\s+डिलीवरी", "सिजेरियन ऑपरेशन", "C-section", "csection"),
    (r"डिलीवरी|delivery|प्रसव", "डिलीवरी", "delivery", "delivery"),
    (r"डायलिसिस|dialysis", "डायलिसिस", "dialysis", ""),
    (r"\bicu\b|आईसीयू", "ICU", "ICU", ""),
    (r"ऑक्सीजन|oxygen", "ऑक्सीजन", "oxygen", ""),
    (r"आ[ँं]ख|\beyes?\b|नेत्र|\baa?nkh", "आँख के डॉक्टर", "an eye doctor", "eye"),
    (r"दा[ँं]त|dental|dentist|\bteeth|\btooth", "दाँत के डॉक्टर", "a dentist", "teeth"),
    (r"गर्भ|प्रेग्नेंसी|pregnan|\banc\b", "गर्भावस्था जाँच", "pregnancy check-ups", "pregnancy"),
    (r"स्त्री\s+रोग|महिला\s+(?:रोग\s+)?डॉक्टर|lady\s+doctor|gyn", "महिला रोग डॉक्टर", "a women's doctor", "women"),
    (
        r"बच्च(?:ों|े)\s+(?:के|का)\s+डॉक्टर|child\s+(?:doctor|specialist)|paediatric|pediatric",
        "बच्चों के डॉक्टर",
        "a child doctor",
        "child",
    ),
    (r"खून\s+चढ़|blood\s+bank|transfusion", "खून चढ़ाने", "blood transfusion", "blood_bank"),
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
    "gaanv", "गाँव", "गांव", "nagar", "नगर", "pur", "colony", "कॉलोनी", "village", "रास्ता", "रास्ते", "रस्ता",
    "rasta", "raasta", "raste", "raaste",
}  # fmt: skip
GENERIC_KEYS = {name_key(w) for w in GENERIC_WORDS}
ROMAN_NUMERALS = {"II", "III", "IV", "VI", "VII"}
WALA = {"वाला", "वाली", "वाले", "wala", "wali", "wale", "waala", "waali", "waale"}
ORIGIN_AFTER = {"से", "se", "say"}  # "हरफला से" = from Harphala
ORIGIN_BEFORE = {"from", "गाँव", "गांव", "gaon", "gaanv", "village"}
ORIGIN_AFTER_VILLAGE = {"गाँव", "गांव", "gaon", "village"}
OF_AFTER = {"के", "का", "की", "ke", "ka", "ki"}  # "हम सिकरोना के हैं", "sikrona ke rehne wale"
OF_THEN = {"हैं", "है", "रहने", "वाले", "निवासी", "hain", "hai", "h", "rehne", "rahne", "wale", "niwasi", "nivasi"}
# "में" / "in" names where the patient is only when they say so ("मोहना में हूँ", "बहन के घर आई हूँ ... मोहना में",
# "we live in X"), or when the app has no village yet; else "पाली में डॉक्टर है?" asks about the Pali centre.
IN_AFTER = {"में", "मे", "me", "mein", "mai", "mei", "main"}
IN_BEFORE = {"in"}
BE_AFTER = {
    "हूँ", "हूं", "हैं", "है", "रहते", "रहती", "रहता", "रहे", "hu", "hun", "hoon", "hain", "hai", "h", "he", "rehte",
    "rehti", "rehta", "rahte", "rahti", "rahta",
}  # fmt: skip
STAY_WORDS = {
    "आई", "आया", "आए", "आये", "घर", "रिश्तेदारी", "ठहरे", "अभी", "रहते", "रहती", "aayi", "aaya", "aaye", "aai", "ghar",
    "rishtedari", "abhi", "rehte", "rehti", "live", "living", "lives", "stay", "staying", "am", "are", "now",
    "currently", "visiting",
}  # fmt: skip
WEAK_CUE_SCORE = 0.92  # "में"/"in" is a weaker sign than "से", so the name must fit better
# Words that may stand before "अस्पताल" without naming one.
PLAIN_BEFORE_HOSPITAL = {
    "सरकारी", "बड़े", "बड़ा", "पास", "नज़दीकी", "नजदीकी", "उस", "इस", "किसी", "दूसरे", "दूसरा", "ज़िला", "जिला", "निजी",
    "प्राइवेट", "उप-मंडल", "सामुदायिक", "का", "के", "की", "में", "से", "the", "a", "nearest", "government", "big",
    "private", "district", "sub-divisional", "this", "that", "another", "any", "civil", "पहले", "सबसे",
    # small words a model writes before "अस्पताल" ("मदद के लिए अस्पताल"): not names of places
    "लिए", "लिये", "को", "पर", "तक", "और", "या", "भी", "ही", "तुरंत", "जल्दी", "वाले", "वाला", "वाली", "अपने", "नज़दीक",
    "नजदीक", "करीब", "उसी", "वही", "कोई", "एक", "सही", "मुफ़्त", "मुफ्त", "to", "for", "at", "in", "of", "and",
    "or", "near", "nearby", "local", "same", "your", "other", "public", "govt", "जल्द", "सीधे", "सीधा", "फ़ौरन",
    "फौरन", "अभी", "वापस", "ज़रूर", "जरूर", "बाद", "फिर", "आज", "कल", "शहर", "नए", "पुराने", "बताए", "जाकर", "directly",
    "straight", "soon", "immediately", "now", "then", "आप", "हम", "वे", "वो", "यह", "वह", "you", "we", "कृपया", "please",
}  # fmt: skip
# "...25 मिनट लगेंगे", "पहुँचें": a verb before "अस्पताल" is not the name of a place
VERB_ENDING = r"(?:ेंगे|ेगा|ेगी|ेंगी|िए|िये|ाएँ|ाएं|ें|ो)$"
# the word before "अस्पताल"; the danda (।) is not part of a word, so "लगेंगे। अस्पताल" is two sentences
WORD_BEFORE_HOSPITAL = r"([\w\u0900-\u0963\u0966-\u097f.]+)\s+(अस्पताल|हॉस्पिटल|hospital|clinic|क्लिनिक)"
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
HOLIDAY = {  # after days and times from Dr. Garima's list: they are the usual week, not a promise for every day
    "hi": "छुट्टी के दिन समय बदल सकता है।",
    "en": "It may change on holidays.",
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


class SafetyCheck(Protocol):
    """Optional second safety check on a brain: {"emergency": bool, "hi", "en"} for the masked question."""

    def emergency_check(self, question: str) -> Json: ...


def _sign_text(text: object) -> str:
    """The model's short name for the sign, shown only in the trace: letters and spaces, at most 40 characters."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\u0900-\u097F]", " ", str(text or ""))).strip()[:40]


def _close(matches: list[tuple[float, Json]]) -> list[Json]:
    """The villages a name may mean: the one it names exactly, else all within 0.05 of the best."""
    exact = [v for score, v in matches if score >= 0.999]
    top = matches[0][0]
    return exact if exact else [v for score, v in matches if score >= top - 0.05]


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
    disease_hi: list[str] = field(default_factory=list)  # named without a sign of it now: no 108 (Q50)
    disease_en: list[str] = field(default_factory=list)
    often_hi: list[str] = field(default_factory=list)  # a sign that comes and goes, not happening now: a doctor
    often_en: list[str] = field(default_factory=list)
    sugar_out_of_range: bool = False
    private: bool = False
    facility_id: str | None = None
    village_code: str | None = None
    village_said: bool = False  # the village came from the question ("मैं मोहना से हूँ"), not the app
    service_hi: str = ""
    service_en: str = ""
    service_id: str = ""  # its id in services.json, when Dr. Garima's list has such a service
    village_choices: list[Json] = field(default_factory=list)
    on_topic: bool = True
    plan_emergency: bool = False  # asks ahead where to go in an emergency: no sign now, the 108 line still said
    asked_name: str = ""  # a hospital named in the question that is not in our data ("Batra Hospital")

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
        village_keys = {
            name_key(n) for v in self.service.villages.values() for n in (v["name"], v.get("name_hi") or "")
        }
        self._tokens = {
            fid: self._distinctive(f, village_keys) for fid, f in self.service.facilities.items() if f["general_public"]
        }

    # ---- understanding -------------------------------------------------------------------------------------------

    @staticmethod
    def _distinctive(f: Json, village_keys: set[str] | None = None) -> set[str]:
        out: set[str] = set()
        for name in (f["name"], f.get("name_hi") or "", *f.get("aliases", [])):
            for w in _words(name):
                if _generic(w):
                    continue
                key = name_key(w)
                short_place = len(key) == 3 and key in (village_keys or set())  # "Dhouj", "धौज": a village's name
                if len(key) >= 4 or short_place or (w.isupper() and len(key) >= 2 and w not in ROMAN_NUMERALS):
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
        plain = _plain(question)
        right_now = bool(_RIGHT_NOW.search(plain))
        u = Understood()
        for pattern, hi, en in _RED_FLAGS:
            if pattern.search(plain):
                u.flags_hi.append(hi)
                u.flags_en.append(en)
        if not right_now and _COMES_AND_GOES.search(plain):  # "चलने पर साँस फूल जाती है": a doctor, not 108
            for hi, en in list(zip(u.flags_hi, u.flags_en, strict=True)):
                if en in SIGNS_THAT_COME_AND_GO:
                    u.flags_hi.remove(hi)
                    u.flags_en.remove(en)
                    u.often_hi.append(hi)
                    u.often_en.append(en)
        if "accident" in u.flags_en and _SCHEME_WORDS.search(plain) and not _HAPPENING_NOW.search(plain):
            u.flags_hi.remove("दुर्घटना")
            u.flags_en.remove("accident")  # "PM-JAY में एक्सीडेंट का इलाज मुफ़्त है?" asks about cover
        named_diseases = [(hi, en) for pattern, hi, en in _DISEASE_NAMES if pattern.search(plain)]
        happening = _HAPPENING_NOW.search(plain) and (right_now or not _LONG_AGO.search(plain))
        if named_diseases and happening:
            for hi, en in named_diseases:
                if hi not in u.flags_hi:
                    u.flags_hi.append(hi)
                    u.flags_en.append(en)
        u.emergency = bool(u.flags_hi)
        if not u.emergency:
            u.disease_hi, u.disease_en = [hi for hi, _ in named_diseases], [en for _, en in named_diseases]
        u.sugar_out_of_range = self._sugar_out_of_range(plain)
        named_need = self._names_a_need(q) or bool(u.disease_hi)
        if u.emergency:
            u.need = "emergency"
        elif u.disease_hi:
            u.need = "hospital"
        elif u.sugar_out_of_range or u.often_hi:
            u.need = "doctor"
        else:
            u.need = next(
                (need for need, pattern in NEED_RULES if re.search(pattern, q, re.I)),
                context_need if context_need in NEEDS else "routine",
            )
        u.topic = next((topic for topic, pattern in TOPIC_RULES if re.search(pattern, q, re.I)), "way")
        hit = next(((hi, en, sid) for pattern, hi, en, sid in SERVICE_NAMES if re.search(pattern, q, re.I)), None)
        if hit:
            u.service_hi, u.service_en, u.service_id = hit
        elif u.topic == "services":
            u.service_hi, u.service_en = "यह", "this"
        if u.topic in ("services", "timing") and re.search(r"कहाँ|कहां|\bkaha+n?\b|where", q, re.I):
            u.topic = "way"  # "डिलीवरी के लिए कहाँ जाएँ": the way, with a caveat
        u.private = bool(re.search(PRIVATE_WORDS, q, re.I))

        # The village: one the patient says in the question wins ("मैं मोहना से हूँ"); else the app's village.
        said, choices, name_words = self._village_in(question, has_village=village_code is not None)
        if said:
            u.village_code, u.village_said = said, True
        elif choices and village_code in {c["code"] for c in choices}:
            u.village_code = village_code  # "पनेहरा से" and the app's village is one of the Panehras
        elif choices:
            u.village_choices = choices
        else:
            u.village_code = village_code

        home = self.service.villages.get(u.village_code or "")
        named = self._facility_in(question, home, skip=name_words)
        if not named and re.search(DISTRICT_WORDS, q, re.I):
            named = self._district_hospital(home)
        u.facility_id = named or (context_facility if u.topic != "way" or not named_need else None)
        if named and not u.emergency and not named_need and context_need not in NEEDS:
            u.need = LEVEL_NEED.get(self.service.facilities[named]["level"], u.need)  # "BK Civil" is a hospital
        if u.topic == "other":
            on_screen = self.service.facilities.get(context_facility or "")
            floor = LEVEL_NEED.get(on_screen["level"]) if on_screen else None
            if floor and NEED_ORDER.index(floor) > NEED_ORDER.index(u.need):
                u.need = floor  # "कोई और?" next to a hospital means another hospital
            u.facility_id = None
        if u.topic == "pmjay" and re.search(NO_CARD_WORDS, q, re.I):
            u.topic = "cost"  # "आयुष्मान कार्ड नहीं है, पैसे लगेंगे?" asks the cost, not about the card list
        if u.topic == "pmjay" and u.emergency:
            u.topic = "way"  # an emergency first: 108 and the nearest hospital, not a list
        card_only = u.topic == "pmjay" and bool(re.search(CARD_WORDS, q, re.I)) and not re.search(CARE_WORDS, q, re.I)
        if u.topic == "pmjay":
            u.need = "hospital"
            listing = bool(re.search(LIST_WORDS, q, re.I))  # "कौन से प्राइवेट अस्पताल...": a list, not one hospital
            u.facility_id = None if listing else named
            u.asked_name = "" if named or listing else self._asked_hospital(question)
        asks_place = u.topic == "way" or (u.topic == "timing" and not u.facility_id)  # "कौन सा अस्पताल 24 घंटे खुला?"
        if not u.emergency and asks_place and re.search(PLAN_EMERGENCY_WORDS, q, re.I):
            u.topic, u.need, u.plan_emergency = "way", "emergency", True
        if not u.emergency and re.search(AMBULANCE_WORDS, q, re.I):
            u.topic, u.need, u.plan_emergency = "way", "emergency", True  # 108 is said first
            u.facility_id = named
        timing_unclear = u.topic == "timing" and not (u.facility_id or re.search(OPEN_WORDS, q, re.I))
        if timing_unclear and re.search(MEDICINE_WORDS, q, re.I):
            u.topic = "medicine_time"  # "दवाई कब लेनी है?" is for the chat, not for directions
        u.on_topic = (
            u.topic != "medicine_time"
            and not card_only
            and bool(
                u.emergency
                or u.plan_emergency
                or named
                or u.topic != "way"
                or named_need
                or re.search(WHERE_WORDS, q, re.I)
                or said
                or choices
            )
        )
        where = re.search(r"कहाँ|कहां|\bkaha+n?\b|where|\bnear|पास|\bpaas\b|नज़दीक|नजदीक", q, re.I)
        if u.on_topic and not u.emergency and not named and not where and self._not_a_place(q):
            u.on_topic = False  # a dose, a greeting or a booking is for the chat; no place is asked
        if u.disease_hi and not (named or u.topic != "way" or re.search(WHERE_WORDS, q, re.I) or said or choices):
            u.on_topic = False  # "can high BP cause a stroke?" is a question for the chat (ASHA module), not a place
        return u

    def _district_hospital(self, home: Json | None) -> str | None:
        """The district hospital nearest the patient's village (Faridabad has one: BK Civil Hospital)."""
        s = self.service
        dh = [f for f in s.facilities.values() if f["level"] == "DH" and f["lat"] is not None]
        if not dh:
            return None
        routes = s.routes.get((home or {}).get("route_code") or (home or {}).get("code") or "", {})
        return str(min(dh, key=lambda f: routes.get(f["id"], (math.inf, math.inf))[1])["id"])

    @staticmethod
    def _not_a_place(q: str) -> bool:
        """A medicine dose or side effect, diet, a greeting only, booking or a video call: not where to go."""
        if any(re.search(words, q, re.I) for words in (DOSE_WORDS, BOOKING_WORDS, CHAT_WORDS)):
            return True
        words = [w for w in _words(q) if w]
        return bool(words) and all(w in GREETING_WORDS for w in words)

    @staticmethod
    def _sugar_out_of_range(plain: str) -> bool:
        """High or low sugar in words, or a reading over 140 or under 70 mg/dl (ASHA NCD module), said in digits or
        words, within a few words of "sugar" (so "65 साल" or "2 baar" elsewhere in the question is not a reading)."""
        if not _SUGAR_RE.search(plain):
            return False
        if _SUGAR_OUT_OF_RANGE.search(plain):
            return True
        tokens = [t for t in re.split(_SEP, plain) if t]
        near: list[float] = []
        for i, t in enumerate(tokens):
            if _SUGAR_RE.fullmatch(t):
                near += _readings(tokens[max(0, i - 3) : i]) + _readings(tokens[i + 1 : i + 8])
        return any(n > 140 or 20 <= n < 70 for n in near)

    @staticmethod
    def _asked_hospital(question: str) -> str:
        """The name before "hospital" when it is not a centre we know: "Kya Batra Hospital ..." -> "Batra"."""
        m = re.search(
            r"((?:[A-Za-z\u0900-\u097f][\w\u0900-\u097f.&'-]*\s+){1,3})(?:hospital|अस्पताल|हॉस्पिटल|nursing\s*home)",
            question,
            re.I,
        )
        words = [w for w in (m.group(1).split() if m else []) if not _generic(w) and w.lower() not in ASK_WORDS]
        return " ".join(words[-2:])

    @staticmethod
    def _names_a_need(q: str) -> bool:
        return any(re.search(pattern, q, re.I) for _, pattern in NEED_RULES)

    def _village_in(self, question: str, has_village: bool = True) -> tuple[str | None, list[Json], set[str]]:
        """(village code or None, choices, the words of the name): the patient's own village, said as "हरफला से",
        "गाँव हरफला", "from Harphala", "हम सिकरोना के हैं" or "मोहना में हूँ"; a name may be two or three words
        ("कबूलपुर बांगर से"). Choices when the name fits several villages ("माजरा से")."""
        words = _words(question)
        low = [w.lower() for w in words]
        n = len(words)
        for i, w in enumerate(words):
            before = low[i - 1] if i else ""
            after = low[i + 1] if i + 1 < n else ""
            after2 = low[i + 2] if i + 2 < n else ""
            near_before = set(low[max(0, i - 6) : i])
            strong_after = (
                after in ORIGIN_AFTER or after in ORIGIN_AFTER_VILLAGE or (after in OF_AFTER and after2 in OF_THEN)
            )
            strong_before = before in ORIGIN_BEFORE
            said_so = after2 in BE_AFTER or bool(near_before & STAY_WORDS)  # "मोहना में हूँ", "we live in X"
            weak_after = after in IN_AFTER and (said_so or not has_village)
            weak_before = before in IN_BEFORE and (said_so or not has_village)
            if not (strong_after or strong_before or weak_after or weak_before):
                continue
            if strong_before or weak_before:
                spans = [words[i : i + k] for k in (3, 2, 1) if i + k <= n]
            else:
                spans = [words[i - k + 1 : i + 1] for k in (3, 2, 1) if i - k + 1 >= 0]
            need = 0.86 if strong_after or strong_before or said_so else WEAK_CUE_SCORE
            best: tuple[float, list[Json], list[str]] | None = None
            for span in spans:
                if all(_generic(x) for x in span) or len(name_key("".join(span))) < 4:
                    continue
                matches = self.service.village_matches(" ".join(span), limit=4, min_score=0.8)
                if matches and (best is None or matches[0][0] > best[0] + 0.01):  # longest name first, on a tie
                    best = (matches[0][0], _close(matches), span)
            if best:
                top, close, span = best
                if len(close) == 1 and top >= need:
                    return str(close[0]["code"]), [], set(span)
                if len(close) > 1 and top >= need:
                    return None, close, set(span)
            part_of = (
                self._villages_with_word(w) if len(name_key(w)) >= 4 and not (strong_before and _generic(w)) else []
            )
            if len(part_of) > 1:
                return None, part_of[:4], {w}  # "माजरा से": which Majra?
        if not has_village:  # no village in the app: a clear village name anywhere ("Fatehpur Billoch nearest ...")
            for k in (3, 2, 1):
                for i in range(n - k + 1):
                    span = words[i : i + k]
                    if any(_generic(x) for x in span) or len(name_key("".join(span))) < 5:
                        continue
                    matches = self.service.village_matches(" ".join(span), limit=3, min_score=WEAK_CUE_SCORE)
                    close = _close(matches) if matches else []
                    if len(close) == 1 and matches[0][0] >= (WEAK_CUE_SCORE if k > 1 else 0.97):
                        return str(close[0]["code"]), [], set(span)
        return None, [], set()

    def _villages_with_word(self, word: str) -> list[Json]:
        """Villages whose name has this word on its own: "majra" -> Majra Gurdas, Pehladpur Majra Deeg, ..."""
        key = name_key(word)
        found = [
            v
            for v in self.service.villages.values()
            if key in {name_key(x) for x in re.split(r"[\s-]+", f"{v['name']} {v.get('name_hi') or ''}") if x}
        ]
        return sorted(found, key=lambda v: (not v.get("pilot"), v["name"]))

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
        all_words = _words(question)
        # "मोहना वाली डिस्पेंसरी" names the centre even when the patient is from Mohna
        centre_words = {w for w, nxt in zip(all_words, [*all_words[1:], ""], strict=True) if nxt.lower() in WALA}
        words = [w for w in all_words if (w not in (skip or set()) or w in centre_words) and not _generic(w)]
        home_keys = {name_key(home["name"]), name_key(home.get("name_hi") or "")} if home else set()
        sector = re.search(r"(?:sector|सेक्टर)\s*-?\s*(\d+)", question, re.I)
        if sector:  # "sector 3 wala": the centre in that sector (FRU-2 Sector 3, not FRU-1 Sector 30)
            in_sector = [
                fid
                for fid in self._tokens
                if re.search(rf"sector\s*-?\s*{sector.group(1)}\b", self.service.facilities[fid]["name"], re.I)
            ]
            if in_sector:
                return max(in_sector, key=lambda fid: self.service.facilities[fid]["level_rank"] or 0)
        found: list[tuple[float, int, str, int]] = []
        for fid, tokens in self._tokens.items():
            score = 0.0
            matched: set[str] = set()  # the question's words that name this centre: two beat one ("फतेहपुर तगा")
            for token in tokens:
                token_key = name_key(token)
                for w in words:
                    if name_key(w) in home_keys and w not in centre_words:
                        continue  # "मैं सीकरी से हूँ" names the village, not the PHC
                    short = len(token_key) < 4 or len(name_key(w)) < 5  # "बढ़ी" is not "Bhankri": short words exactly
                    s = (1.0 if name_key(w) == token_key else 0.0) if short else alike(w, token)
                    score = max(score, s)
                    if s >= 0.86:
                        matched.add(w)
            hits = len(matched)
            if score >= 0.86:
                found.append((score, self.service.facilities[fid]["level_rank"] or 0, fid, hits))
        if not found:
            return None
        level = next((lv for lv, pattern in LEVEL_WORDS if re.search(pattern, question, re.I)), None)
        facilities = self.service.facilities
        found.sort(key=lambda r: (r[0], r[3], facilities[r[2]]["level"] == level, r[1]), reverse=True)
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
        offers = self.answers.offers(f)
        if offers:  # on Dr. Garima's list: her services, days and times
            facts |= {
                "listed": True,
                "offers": offers,
                "timings": "; ".join(f"{o['en']}: {o['whenEn'] or 'ask'}" for o in offers),
                "services": ", ".join(o["en"] for o in offers),
            }
        ctx.facts.append(facts)
        return facts

    def tool_ayushman(self, ctx: Context, u: Understood) -> Json:
        """The official PM-JAY list of 3 Aug 2026 (Q44): is a named hospital on it, or which listed hospitals are
        nearest by road. A hospital we cannot find on the list is said to be "not found", with the helpline."""
        fact: Json = {"status": "pmjay", "pmjayChecked": True, "listDate": PMJAY_LIST_DATE["en"], "hospitals": []}
        if u.facility_id:
            f = self.service.facilities[u.facility_id]
            on = f.get("pmjay") == "Yes"
            fact |= {
                "id": f["id"],
                "asked": f["name"],
                "askedHi": f["name_hi"] or f["name"],
                "onList": on,
                "pmjay": on,
                "phone": f.get("phone"),
            }
            fact |= {
                "stepHi": f"आयुष्मान सूची में खोजा → {fact['askedHi']}: {'है' if on else 'नहीं'}",
                "stepEn": f"Checked the PM-JAY list → {f['name']}: {'on it' if on else 'not on it'}",
            }
        elif u.asked_name:
            fact |= {
                "asked": u.asked_name,
                "askedHi": u.asked_name,
                "onList": False,
                "phone": None,
                "stepHi": f"आयुष्मान सूची में खोजा → {u.asked_name}: नहीं मिला",
                "stepEn": f"Checked the PM-JAY list → {u.asked_name}: not found",
            }
        else:
            village = self.service.villages[ctx.village]
            eye = bool(re.search(EYE_WORDS, u.service_en or "", re.I))
            rows = []
            for car_min, km, f in self.service.candidates(village, "hospital", include_private=True):
                if f.get("pmjay") != "Yes" or (u.private and f["ownership"] == "Public"):
                    continue
                if bool(re.search(EYE_WORDS, f["name"], re.I)) != eye:
                    continue  # an eye centre only for an eye question
                mode, minutes = self.service.travel(village, f, km, car_min)
                trip = self.answers.trip(km, mode, minutes)
                rows.append(
                    {
                        "id": f["id"],
                        "name": f["name"],
                        "nameHi": f["name_hi"] or f["name"],
                        "pmjay": True,
                        "government": f["ownership"] == "Public",
                        "phone": f.get("phone"),
                        "distanceHi": trip["distanceHi"],
                        "distanceEn": trip["distanceEn"],
                    }
                )
            fact["hospitals"] = rows[:3]
            names = ", ".join(h["nameHi"] for h in fact["hospitals"]) or "कोई नहीं"
            fact |= {
                "stepHi": f"आयुष्मान सूची के सबसे पास के अस्पताल → {names}",
                "stepEn": "Nearest hospitals on the PM-JAY list → "
                + (", ".join(h["name"] for h in fact["hospitals"]) or "none"),
            }
        ctx.facts.append(fact)
        return fact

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
            "listed": "offers" in f,
            "offers": f.get("offers", []),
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
        model = brain or self.brain
        check = None if u.emergency else getattr(model, "emergency_check", None)
        started = time.monotonic()
        second = _SAFETY_CALLS.submit(check, self.mask(q)) if check else None
        out = self._answer(q, u, model, facility_id, include_private, exclude)
        if second is None:
            return out
        caught, step = self._second_check(second, started)
        if caught:  # the rules missed it: answer again as an emergency, with our own checked answer (no model)
            rules_step = out["trace"][0]
            u.flags_hi, u.flags_en = [_sign_text(caught["hi"]) or "AI"], [_sign_text(caught["en"]) or "AI"]
            u.emergency, u.need, u.on_topic = True, "emergency", True
            u.disease_hi, u.disease_en, u.often_hi, u.often_en = [], [], [], []
            if u.topic in ("pmjay", "medicine_time"):
                u.topic = "way"
            out = self._answer(q, u, None, facility_id, include_private, exclude)
            out["trace"][0] = rules_step
        out["trace"].insert(1, step)
        out["secondCheck"] = "emergency" if caught else ("no emergency" if step["ok"] is True else "unavailable")
        return out

    def _second_check(self, second: Future[Json], started: float) -> tuple[Json | None, Json]:
        """(the model's sign if it found an emergency, else None; the trace step)."""
        try:
            found = second.result(timeout=max(0.0, SAFETY_DEADLINE_S - (time.monotonic() - started)))
        except Exception as error:  # slow network, quota, bad reply: the rules' check stands
            logger.warning("[DirectionsAgent] second safety check unavailable: %s", type(error).__name__)
            return None, {
                "kind": "safety",
                "ok": None,
                "hi": "दूसरी जाँच (AI) अभी उपलब्ध नहीं → नियमों वाली जाँच मान्य",
                "en": f"Second check (AI) unavailable ({type(error).__name__}) → the rules' check stands",
            }
        if found.get("emergency") is True:
            sign_hi, sign_en = _sign_text(found.get("hi")), _sign_text(found.get("en"))
            return found, {
                "kind": "safety",
                "ok": False,
                "hi": f"दूसरी जाँच (AI): आपातकाल हो सकता है{f' ({sign_hi})' if sign_hi else ''} → सबसे पहले 108",
                "en": f"Second check (AI): may be an emergency{f' ({sign_en})' if sign_en else ''} → 108 first",
            }
        return None, {
            "kind": "safety",
            "ok": True,
            "hi": "दूसरी जाँच (AI): आपातकाल नहीं",
            "en": "Second check (AI): no emergency",
        }

    def _answer(
        self,
        q: str,
        u: Understood,
        model: Brain | None,
        facility_id: str | None,
        include_private: bool,
        exclude: list[str] | None,
    ) -> Json:
        trace = [self._safety_step(u)]
        if not u.on_topic:
            return self._reply("not_directions", u, NOT_DIRECTIONS, trace)
        village = self.service.villages.get(u.village_code or "")
        if village is None and u.village_choices:
            options = u.village_choices[:3]
            names = " या ".join(v["name_hi"] or v["name"] for v in options)
            names_en = " or ".join(v["name"] for v in options)
            which = {"hi": f"आप किस गाँव से हैं: {names}?", "en": f"Which village are you from: {names_en}?"}
            out = self._reply("ask", u, self._sos_first(u, which), trace)
            out["choices"] = [self.answers.village(v) for v in u.village_choices[:4]]
            return out
        if village is None:
            return self._reply("need_village", u, self._sos_first(u, NEED_VILLAGE), trace)
        trace.append({"kind": "understand", "ok": True, **self._understood_text(u, village)})
        shown = {x for x in (exclude or [])[:MAX_EXCLUDE] if isinstance(x, str)}
        if u.topic == "other" and facility_id:
            shown.add(facility_id)
        ctx = Context(village=village["code"], need=u.need, private=include_private or u.private, exclude=shown)
        draft, steps = self._rule_brain(u, ctx)
        trace.extend(steps)
        reply, used = draft, "rules"
        if model is not None:
            reply, used = self._model_reply(model, q, u, ctx, draft, trace)
        answer = next((a for a in reversed(ctx.answers) if a.get("status") == "ok"), None)
        if used != "rules" and u.topic == "way" and answer:
            reply = self._with_way(reply, answer)
        if u.emergency:
            reply = {"hi": f"{EMERGENCY_LINE['hi']} {reply['hi']}", "en": f"{EMERGENCY_LINE['en']} {reply['en']}"}
        elif u.plan_emergency and "108" not in reply["hi"]:
            line = PLAN_EMERGENCY_LINE
            reply = {"hi": f"{line['hi']} {reply['hi']}", "en": f"{line['en']} {reply['en']}"}
        out = self._reply("ok", u, reply, trace)
        out.update(question=q, brain=used, answer=answer, followUps=self._follow_ups(u))
        if answer:
            out["understood"]["facilityId"] = answer["facility"]["id"]
        return out

    @staticmethod
    def _with_way(reply: dict[str, str], answer: Json) -> dict[str, str]:
        """A question about the way gets the way. The model sometimes gives only the centre, its distance and phone
        ("सबसे पास अस्पताल कोराली है, 14 किमी"): then the steps from our data are added, word for word."""
        middle = [s for s in answer.get("steps") or [] if s.get("kind") in ("via", "road", "canal", "rail")]
        if not middle or "होते हुए" in reply["hi"] or re.search(r"\bvia\b", reply["en"], re.I):
            return reply
        hi = "रास्ता: " + "; ".join(s["hi"] for s in middle) + "।"
        en = "The way: " + "; ".join(s["en"][:1].lower() + s["en"][1:] for s in middle) + "."
        return {"hi": f"{reply['hi']} {hi}", "en": f"{reply['en']} {en}" if reply.get("en") else en}

    @staticmethod
    def _sos_first(u: Understood, reply: dict[str, str]) -> dict[str, str]:
        """An emergency is never held up by a question back: 108 comes first."""
        if not u.emergency:
            return reply
        return {"hi": f"{EMERGENCY_LINE['hi']} {reply['hi']}", "en": f"{EMERGENCY_LINE['en']} {reply['en']}"}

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
        if u.disease_hi:
            return {
                "kind": "safety",
                "ok": True,
                "hi": f"सुरक्षा जाँच: {', '.join(u.disease_hi)} का नाम है, पर अभी कोई लक्षण नहीं बताया → सबसे पास का अस्पताल",
                "en": f"Safety check: names {', '.join(u.disease_en)}, but no sign of it now → nearest hospital",
            }
        if u.often_hi:
            return {
                "kind": "safety",
                "ok": True,
                "hi": f"सुरक्षा जाँच: {', '.join(u.often_hi)} कभी-कभी होता है, अभी नहीं → डॉक्टर",
                "en": f"Safety check: {', '.join(u.often_en)} that comes and goes, not happening now → a doctor",
            }
        if u.sugar_out_of_range:
            return {
                "kind": "safety",
                "ok": True,
                "hi": "सुरक्षा जाँच: आपातकाल के संकेत नहीं मिले · शुगर सामान्य से ज़्यादा या कम → डॉक्टर (आशा NCD मॉड्यूल)",
                "en": "Safety check: no emergency signs · sugar above or below normal → a doctor (ASHA NCD module)",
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
            "pmjay": "आयुष्मान (PM-JAY)",
            "ownership": "सरकारी या निजी",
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
        if u.topic == "pmjay":
            result = self.tool_ayushman(ctx, u)
            trace.append(self._tool_step(result["stepHi"], result["stepEn"]))
        elif u.topic == "other":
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
        if r.get("status") == "pmjay":
            return DirectionsAgent._say_ayushman(r)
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
            if u.service_id and r.get("listed"):
                return DirectionsAgent._say_service(u, r, call_hi, call_en)
            timed = [o for o in r.get("offers", []) if o.get("whenEn")]
            if timed:  # Dr. Garima's list: the main one or two, as she gave them; the same times said once
                main = sorted(timed, key=lambda o: o["service"] not in ("doctor", "pregnancy"))[:2]
                groups: dict[str, list[Json]] = {}
                for o in main:
                    groups.setdefault(o["whenEn"], []).append(o)
                parts_hi = [" और ".join(o["hi"] for o in g) + f": {g[0]['whenHi']}" for g in groups.values()]
                parts_en = [" and ".join(o["en"] for o in g) + f": {g[0]['whenEn']}" for g in groups.values()]
                return {
                    "hi": f"{name_hi} — " + "; ".join(parts_hi) + f"। {HOLIDAY['hi']}",
                    "en": f"{name_en} — " + "; ".join(parts_en) + f". {HOLIDAY['en']}",
                }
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
        if u.topic == "ownership":
            kind_hi, kind_en = ("सरकारी", "a government") if r.get("government") else ("निजी (प्राइवेट)", "a private")
            card_hi = " यह आयुष्मान भारत (PM-JAY) की सूची में है।" if r.get("pmjay") else ""
            card_en = " It is on the Ayushman Bharat (PM-JAY) list." if r.get("pmjay") else ""
            return {
                "hi": f"{name_hi} एक {kind_hi} केंद्र है।{card_hi}",
                "en": f"{name_en} is {kind_en} centre.{card_en}",
            }
        if u.topic == "services":
            if u.service_id and r.get("listed"):
                return DirectionsAgent._say_service(u, r, call_hi, call_en)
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
        text_hi = DirectionsAgent._short(r["fullAnswerHi"].removeprefix(SOS["hi"]))
        text_en = f"{name_en}, {r['distanceEn']}, {r['timeEn']}."
        if u.topic == "other":
            text_hi, text_en = f"एक और विकल्प: {text_hi}", f"Another option: {text_en}"
        if u.service_id and r.get("listed"):
            said = DirectionsAgent._say_service(u, r, call_hi, call_en)
            text_hi, text_en = f"{text_hi} {said['hi']}", f"{text_en} {said['en']}"
        elif u.service_hi:
            text_hi += f" वहाँ {u.service_hi} की सुविधा है या नहीं, यह अभी पक्का नहीं है: {call_hi}"
            text_en += f" We do not know yet whether it has {u.service_en}: {call_en}"
        return {"hi": text_hi, "en": text_en}

    @staticmethod
    def _say_service(u: Understood, r: Json, call_hi: str, call_en: str) -> dict[str, str]:
        """A centre on Dr. Garima's list and a service she names: yes with her days and times, or no."""
        name_hi, name_en = r["nameHi"], r["name"]
        o = next((o for o in r.get("offers", []) if o["service"] == u.service_id), None)
        if o is None:
            return {
                "hi": f"हमारी सूची के अनुसार {name_hi} में {u.service_hi} की सुविधा नहीं है।",
                "en": f"As per our list, {name_en} does not have {u.service_en}.",
            }
        if o.get("whenEn"):
            all_day = any(t.get("allDay") for t in o.get("times", []))
            note_hi, note_en = ("", "") if all_day else (f" {HOLIDAY['hi']}", f" {HOLIDAY['en']}")
            return {
                "hi": f"हाँ। {name_hi} — {o['hi']}: {o['whenHi']}।{note_hi}",
                "en": f"Yes. {name_en} — {o['en']}: {o['whenEn']}.{note_en}",
            }
        return {
            "hi": f"हाँ। {name_hi} — {o['hi']}। समय के लिए {call_hi}",
            "en": f"Yes. {name_en} — {o['en']}. {call_en}",
        }

    @staticmethod
    def _say_ayushman(r: Json) -> dict[str, str]:
        date_hi, date_en = PMJAY_LIST_DATE["hi"], PMJAY_LIST_DATE["en"]
        helpline_hi, helpline_en = "आयुष्मान हेल्पलाइन 14555", "the Ayushman helpline 14555"
        if r.get("asked"):
            if r["onList"]:
                phone = f"{phone_spoken(r['phone'])} या " if r.get("phone") else ""
                return {
                    "hi": f"हाँ, {r['askedHi']} आयुष्मान भारत (PM-JAY) की आधिकारिक सूची ({date_hi}) में है। "
                    f"इलाज से पहले {phone}{helpline_hi} पर पूछ लें।",
                    "en": f"Yes, {r['asked']} is on the official Ayushman Bharat (PM-JAY) list ({date_en}). "
                    f"Before treatment, check with the hospital or {helpline_en}.",
                }
            return {
                "hi": f"{r['askedHi']} आयुष्मान भारत (PM-JAY) की आधिकारिक सूची ({date_hi}) में हमें नहीं मिला। "
                f"पक्का करने के लिए {helpline_hi} पर फ़ोन करें।",
                "en": f"We did not find {r['asked']} on the official Ayushman Bharat (PM-JAY) list ({date_en}). "
                f"To be sure, call {helpline_en}.",
            }
        if not r["hospitals"]:
            return {
                "hi": f"आपके पास आयुष्मान सूची वाला कोई अस्पताल हमें नहीं मिला। {helpline_hi} पर पूछें।",
                "en": f"We found no hospital on the Ayushman list near you. Please ask {helpline_en}.",
            }
        listed_hi = ", ".join(f"{h['nameHi']} ({h['distanceHi']})" for h in r["hospitals"])
        listed_en = ", ".join(f"{h['name']} ({h['distanceEn']})" for h in r["hospitals"])
        return {
            "hi": f"आयुष्मान भारत (PM-JAY) की आधिकारिक सूची ({date_hi}) में आपके सबसे पास: {listed_hi}। "
            f"इलाज से पहले अस्पताल या {helpline_hi} पर पूछ लें।",
            "en": f"Nearest to you on the official Ayushman Bharat (PM-JAY) list ({date_en}): {listed_en}. "
            f"Before treatment, check with the hospital or {helpline_en}.",
        }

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
            out = _MODEL_CALLS.submit(brain.answer, self.mask(q), context, tools).result(timeout=MODEL_DEADLINE_S)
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
        for match in re.finditer(WORD_BEFORE_HOSPITAL, text, re.I):
            word = match.group(1)
            if word.lower() in PLAIN_BEFORE_HOSPITAL or not name_key(word) or re.search(VERB_ENDING, word):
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
            checked = [f for f in ctx.facts if f.get("pmjayChecked")]
            says_no = re.search(r"नहीं|नही|\bnot\b|\bno\b|n't", text, re.I)
            if not (checked and not any(f.get("onList") for f in checked) and says_no):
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
        parts += [f"{PMJAY_LIST_DATE['hi']} {PMJAY_LIST_DATE['en']}" for f in ctx.facts if f.get("pmjayChecked")]
        parts += [
            f"{h['nameHi']} {h['name']} {h['distanceHi']} {h['distanceEn']} {h.get('phone') or ''}"
            for f in ctx.facts
            for h in f.get("hospitals", [])
        ]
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
