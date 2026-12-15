"""The directions module (app/modules/directions): service, answers, agent, checker, Gemini brain and routes.

Village codes: Harphala 63510, Mohna 63582. Centres: SDH Ballabgarh FBD-083, BK Civil (district) FBD-084, PHC Seekri
FBD-072, CHC Pali FBD-079, CHC Kurali FBD-078.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config import reset_settings
from app.modules.directions import agent as agent_module
from app.modules.directions import router as directions_router
from app.modules.directions.agent import Context, DirectionsAgent, Tool
from app.modules.directions.gemini import URL, GeminiBrain, parse_reply
from app.modules.directions.names import alike, deva_to_roman, name_key
from app.modules.directions.router import get_agent
from app.modules.directions.service import SOS, Json, spoken
from tests.conftest import make_settings

HARPHALA, MOHNA = "63510", "63582"


@pytest.fixture(scope="module")
def agent() -> DirectionsAgent:
    return get_agent()


def level(agent: DirectionsAgent, result: Json) -> str:
    return str(agent.service.facilities[result["answer"]["facility"]["id"]]["level"])


# ---- names ---------------------------------------------------------------------------------------------------------


def test_spellings_of_one_village_share_a_key() -> None:
    assert name_key("Chhainsa(202)") == name_key("CHAINSA") == name_key("chainsa")
    assert alike("Chhainsa", "Chhansa") > 0.86 and alike("मोहना", "Mohna") > 0.86


def test_single_character_nukta_letters_are_kept() -> None:
    # 'ड़' typed as one character (U+095C) used to be dropped: 'पड़ोस' came out as 'ps'.
    assert deva_to_roman("पड़ोस") == deva_to_roman("पड़ोस") == "paros"


# ---- answers -------------------------------------------------------------------------------------------------------


def test_village_search_tolerates_spelling(agent: DirectionsAgent) -> None:
    found = agent.answers.villages("harfla")
    assert found["villages"][0]["code"] == HARPHALA
    assert found["villages"][0]["nameHi"] == "हरफला"


def test_nearby_lists_centres_nearest_first(agent: DirectionsAgent) -> None:
    near = agent.answers.nearby(HARPHALA)
    minutes = [f["minutes"] for f in near["facilities"] if f["mode"] == "auto"]
    assert near["status"] == "ok" and len(minutes) > 5
    assert minutes == sorted(minutes), "nearest by travel time"
    assert near["facilities"][0]["id"] == "FBD-072"
    assert agent.answers.nearby("99999")["status"] == "unknown_village"


def test_emergency_answer_starts_with_108(agent: DirectionsAgent) -> None:
    a = agent.answers.directions(need="emergency", village_code=HARPHALA)
    assert a["status"] == "ok" and a["emergency"] is True
    assert a["textHi"].startswith(SOS["hi"]) and a["textEn"].startswith(SOS["en"])
    assert a["speakHi"].startswith("यह गंभीर लक्षण हो सकता है") and "किलोमीटर" in a["speakHi"]
    assert a["facility"]["level"] in ("CHC", "SDH", "DH")
    assert a["steps"][0]["kind"] == "start" and len(a["steps"]) <= 5


def test_the_way_to_a_chosen_centre(agent: DirectionsAgent) -> None:
    a = agent.answers.directions(need="hospital", village_code=HARPHALA, facility_id="FBD-084")
    assert a["facility"]["id"] == "FBD-084" and a["roadKm"] > 10
    seekri = agent.answers.directions(need="doctor", village_code=HARPHALA, facility_id="FBD-072")
    assert len(seekri["routeLine"]) > 2, "the road drawn on the map"


def test_an_unclear_village_name_is_asked_back(agent: DirectionsAgent) -> None:
    a = agent.answers.directions(need="routine", village_text="पनेहरा")
    assert a["status"] == "ask" and len(a["choices"]) >= 2


def test_gps_inside_a_village_finds_it(agent: DirectionsAgent) -> None:
    v = agent.service.villages[HARPHALA]
    a = agent.answers.directions(need="doctor", gps={"lat": v["lat"], "lon": v["lon"], "accuracy": 20})
    assert a["status"] == "ok" and a["village"]["code"] == HARPHALA


# ---- the agent: safety, need, conversation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "मेरे पापा को सीने में दर्द है, कौन से अस्पताल ले जाएँ?",
        "papa ko seene me dard ho raha hai",
        "chhati me bahut dard hai",
        "दादी को साँस नहीं आ रही",
        "बच्चे को झटके आ रहे हैं",
        "munh tedha ho gaya, bol nahi pa rahe",
        "साँप ने काट लिया",
        # Dr. Garima's list (Q53, ASHA NCD module)
        "papa ki ek aankh se achanak dikhna band ho gaya",
        "मेरी आँखों के आगे अंधेरा छा गया",
        "माँ को चक्कर आ रहे हैं",
        "I feel dizzy and unsteady",
        "सिर में अचानक बहुत तेज़ दर्द है",
        "sudden severe headache",
        "papa ko bolne me dikkat ho rahi hai",
        "ek taraf kamzori aa gayi",
        "जबड़े में दर्द और पसीना आ रहा है",
        "left arm me dard ho raha hai",
        # a disease that is happening now (Q50)
        "papa ko heart attack aaya hai",
        "dadi ko lakwa maar gaya",
        "मेरे पिता को दिल का दौरा पड़ा है",
    ],
)
def test_emergency_signs_put_108_first(agent: DirectionsAgent, question: str) -> None:
    r = agent.ask(question, village_code=HARPHALA)
    assert r["status"] == "ok" and r["understood"]["emergency"] is True
    assert r["reply"]["hi"].startswith(SOS["hi"].strip()) and r["reply"]["en"].startswith(SOS["en"].strip())
    assert r["trace"][0] == {**r["trace"][0], "kind": "safety", "ok": False}
    assert level(agent, r) in ("CHC", "SDH", "DH")


@pytest.mark.parametrize(
    "question",
    [
        "heart attack ka ilaj kahan hota hai?",
        "दिल का दौरा पड़ने पर कहाँ जाएँ?",
        "stroke ke liye kaunsa hospital paas hai?",
    ],
)
def test_a_disease_named_without_a_sign_gets_a_hospital_not_108(agent: DirectionsAgent, question: str) -> None:
    r = agent.ask(question, village_code=HARPHALA)
    assert r["status"] == "ok" and r["understood"]["emergency"] is False
    assert r["understood"]["need"] == "hospital" and level(agent, r) in ("CHC", "SDH", "DH")
    assert "108" not in r["reply"]["hi"] and r["trace"][0]["ok"] is True and "no sign of it now" in r["trace"][0]["en"]


def test_a_question_about_a_disease_is_left_to_the_chat(agent: DirectionsAgent) -> None:
    assert agent.ask("can high BP cause stroke?", village_code=HARPHALA)["status"] == "not_directions"


@pytest.mark.parametrize(
    "question",
    [
        "कमर दर्द है, डॉक्टर कहाँ मिलेगा?",
        "सिर दर्द है, दवा कहाँ मिलेगी",
        "मुझे अस्पताल के चक्कर लगाने पड़ते हैं, पास वाला कौन सा है",
        "अस्पताल दिखाई नहीं दे रहा, रास्ता बताओ",
        "aankh ka doctor kahan hai",
        "can't see the hospital on the map",
    ],
)
def test_everyday_words_are_not_emergencies(agent: DirectionsAgent, question: str) -> None:
    assert agent.understand(question).emergency is False


@pytest.mark.parametrize(
    "question",
    ["सिर में बहुत तेज़ दर्द है", "Chalne par meri saans phool jati hai", "पैर सुन्न हो जाता है देर तक बैठने से"],
)
def test_signs_that_are_not_sudden_or_come_and_go_go_to_a_doctor(agent: DirectionsAgent, question: str) -> None:
    u = agent.understand(question, HARPHALA)  # Dr. Garima's sign is a *sudden* severe headache (Q53)
    assert u.emergency is False and u.need == "doctor"


def test_the_safety_bank() -> None:
    """377 questions from Dr. Garima's signs (Q53) and look-alikes (Q50) in Hindi, Hinglish, English, typed without
    nukta, and as Sarvam's speech-to-text writes them; plus sugar readings in digits and words (ASHA NCD module).
    Built by facility-geocoding/eval/build_safety_bank.py."""
    agent = get_agent()
    bank = json.loads((Path(__file__).parent.parent / "fixtures" / "directions_safety_bank.json").read_text("utf-8"))
    wrong = []
    for item in bank:
        u = agent.understand(item["q"], HARPHALA)
        if item["expect"] in ("108", "not 108"):
            ok = u.emergency == (item["expect"] == "108")
        else:
            ok = (u.need == "doctor") == (item["expect"] == "doctor")
        if not ok:
            wrong.append(f"{item['id']} {item['q']} (expected {item['expect']}, got {u.need})")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    ("question", "need"),
    [
        ("meri sugar 350 hai, kahan jaun?", "doctor"),
        ("शुगर बहुत बढ़ी हुई है, कहाँ दिखाऊँ?", "doctor"),
        ("sugar low ho gayi hai, kahan jaun?", "doctor"),
        ("sugar 120 hai, check kahan karaun?", "routine"),
        ("sugar test kahan hoga?", "routine"),
    ],
)
def test_sugar_out_of_range_goes_to_a_doctor(agent: DirectionsAgent, question: str, need: str) -> None:
    """ASHA NCD module: a random sugar over 140 mg/dl goes to the medical officer; under 70 is low sugar."""
    r = agent.ask(question, village_code=HARPHALA)
    assert r["status"] == "ok" and r["understood"]["need"] == need and r["understood"]["emergency"] is False
    if need == "doctor":
        assert level(agent, r) in ("PHC", "CHC", "SDH", "DH")


@pytest.mark.parametrize(
    ("question", "need", "levels"),
    [
        ("बीपी की जाँच कहाँ कराऊँ?", "routine", ("SHC", "PHC", "CHC", "SDH", "DH")),
        ("बुखार है, डॉक्टर को कहाँ दिखाऊँ?", "doctor", ("PHC", "CHC", "SDH", "DH")),
        ("डिलीवरी के लिए कहाँ जाएँ?", "hospital", ("CHC", "SDH", "DH")),
    ],
)
def test_level_of_care(agent: DirectionsAgent, question: str, need: str, levels: tuple[str, ...]) -> None:
    r = agent.ask(question, village_code=HARPHALA)
    assert r["understood"]["need"] == need
    assert level(agent, r) in levels


def test_follow_up_about_the_centre_on_screen(agent: DirectionsAgent) -> None:
    r = agent.ask("इसका फ़ोन नंबर?", village_code=HARPHALA, facility_id="FBD-083", need="hospital")
    assert r["reply"]["hi"] == "बल्लभगढ़ उप-मंडल (सरकारी) अस्पताल का फ़ोन नंबर 92679 76577 है।"
    assert r["speak"]["hi"].endswith("9 2 6 7 9, 7 6 5 7 7 है।")


def test_another_centre_twice_gives_two_new_centres(agent: DirectionsAgent) -> None:
    first = agent.ask("कोई और पास में?", village_code=HARPHALA, facility_id="FBD-083", need="hospital")
    one = first["understood"]["facilityId"]
    second = agent.ask(
        "कोई और पास में?", village_code=HARPHALA, facility_id=one, need="hospital", exclude=["FBD-083", one]
    )
    two = second["understood"]["facilityId"]
    assert len({"FBD-083", one, two}) == 3
    assert first["reply"]["hi"].startswith("एक और विकल्प:")
    assert {agent.service.facilities[f]["level"] for f in (one, two)} <= {"CHC", "SDH", "DH"}


def test_the_village_said_in_the_question_wins(agent: DirectionsAgent) -> None:
    r = agent.ask("मैं मोहना से हूँ, डॉक्टर कहाँ मिलेगा?", village_code=HARPHALA)
    assert r["understood"]["villageCode"] == MOHNA and r["understood"]["villageSaid"] is True
    assert "(आपके सवाल से)" in r["trace"][1]["hi"]


def test_a_named_centre_sets_the_need_from_its_level(agent: DirectionsAgent) -> None:
    r = agent.ask("BK Civil kaise jaun?", village_code=HARPHALA)
    assert r["understood"]["facilityId"] == "FBD-084" and r["understood"]["need"] == "hospital"
    assert r["reply"]["hi"].count("।") <= 3


def test_distance_in_hinglish(agent: DirectionsAgent) -> None:
    r = agent.ask("BK Civil kitni door hai?", village_code=HARPHALA)
    assert r["understood"]["topic"] == "distance"
    assert r["reply"]["hi"].startswith("बी.के. सिविल अस्पताल") and "लगभग 18 किमी दूर है" in r["reply"]["hi"]
    assert "18 किलोमीटर" in r["speak"]["hi"]


def test_honest_about_what_we_do_not_know(agent: DirectionsAgent) -> None:
    r = agent.ask("कब खुलता है?", village_code=HARPHALA, facility_id="FBD-072", need="doctor")
    assert "पक्का नहीं है" in r["reply"]["hi"] and "99916 55919" in r["reply"]["hi"]


def test_without_a_village_it_asks_for_one(agent: DirectionsAgent) -> None:
    assert agent.ask("सबसे पास का अस्पताल कहाँ है?")["status"] == "need_village"
    assert agent.ask("मैं पनेहरा से हूँ, अस्पताल कहाँ है")["status"] == "ask"


def test_other_questions_are_left_to_the_chat(agent: DirectionsAgent) -> None:
    assert agent.ask("दवाई कब लेनी है?", village_code=HARPHALA)["status"] == "not_directions"
    assert agent.ask("", village_code=HARPHALA)["status"] == "bad_request"


def test_spoken_text() -> None:
    assert spoken("फ़ोन 98996 92259, 18 किमी") == "फ़ोन 9 8 9 9 6, 9 2 2 5 9, 18 किलोमीटर"
    assert spoken("18 km, phone 9899692259", "en") == "18 kilometres, phone 9 8 9 9 6, 9 2 2 5 9"
    assert spoken("108 पर फ़ोन करें") == "108 पर फ़ोन करें"


# ---- the checker and the model path --------------------------------------------------------------------------------


class FakeBrain:
    """A model that answers with the given text after calling the tools it is told to."""

    def __init__(self, hi: str, en: str = "", calls: tuple[tuple[str, str], ...] = (), fail: bool = False) -> None:
        self.hi, self.en, self.calls, self.fail = hi, en, calls, fail
        self.seen: list[tuple[str, Json]] = []

    def answer(self, question: str, context: Json, tools: dict[str, Tool]) -> Json:
        self.seen.append((question, context))
        if self.fail:
            raise TimeoutError("slow network")
        results = [tools[name](arg) for name, arg in self.calls]
        self.seen.append(("results", {"results": results}))
        return {"hi": self.hi, "en": self.en, "calls": [f"{n}({a})" for n, a in self.calls]}


def test_a_grounded_model_answer_is_kept(agent: DirectionsAgent) -> None:
    brain = FakeBrain("बल्लभगढ़ का अस्पताल सबसे पास है। फ़ोन 92679 76577 है।", calls=(("nearest_centre", "hospital"),))
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=brain)
    assert r["brain"] == "gemini" and r["reply"]["hi"].startswith("बल्लभगढ़")
    assert r["trace"][-1]["kind"] == "check" and r["trace"][-1]["ok"] is True


@pytest.mark.parametrize(
    "hi",
    [  # Gemini 3.5 Flash wrote these on 15 Dec; the word before "अस्पताल" was read as a hospital's name
        "सबसे पास बल्लभगढ़ का अस्पताल है। मदद के लिए अस्पताल के नंबर 9267976577 पर फ़ोन करें।",
        "बल्लभगढ़ का अस्पताल 12 किमी दूर है, ऑटो से 25 मिनट लगेंगे। अस्पताल का नंबर 9267976577 है।",
        "जल्द अस्पताल पहुँचें। बल्लभगढ़ का अस्पताल 12 किमी दूर है।",
        "सीधे अस्पताल जाएँ: बल्लभगढ़ का अस्पताल, फ़ोन 9267976577।",
    ],
)
def test_small_words_before_hospital_are_not_taken_for_a_place(agent: DirectionsAgent, hi: str) -> None:
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=FakeBrain(hi, calls=(("nearest_centre", "hospital"),)))
    assert r["brain"] == "gemini" and r["trace"][-1]["ok"] is True


@pytest.mark.parametrize(
    ("question", "says"),
    [
        ("Kya Batra Hospital Faridabad mein Ayushman card chalta hai?", "नहीं मिला"),  # not on the 3 Aug 2026 list
        ("Amrita Hospital Faridabad mein Ayushman card se ilaj hota hai?", "हाँ"),
        ("BK Civil mein ayushman card chalega?", "हाँ"),
    ],
)
def test_ayushman_for_a_named_hospital_comes_from_the_official_list(
    agent: DirectionsAgent, question: str, says: str
) -> None:
    r = agent.ask(question, village_code=HARPHALA)
    assert r["understood"]["topic"] == "pmjay" and says in r["reply"]["hi"] and "14555" in r["reply"]["hi"]


def test_which_private_hospitals_take_ayushman_lists_the_nearest_on_the_list(agent: DirectionsAgent) -> None:
    r = agent.ask("Ballabgarh ke paas kaun se private hospital Ayushman card lete hain?", village_code=HARPHALA)
    listed = next(f for f in agent.service.facilities.values() if f["name"] == "GOYAL HOSPITAL" or "Goyal" in f["name"])
    assert r["understood"]["topic"] == "pmjay" and (listed.get("name_hi") or listed["name"]) in r["reply"]["hi"]
    assert "बल्लभगढ़ उप-मंडल" not in r["reply"]["hi"]  # private only, as asked


def test_an_ayushman_question_in_an_emergency_gets_108_first(agent: DirectionsAgent) -> None:
    r = agent.ask("bhai ka accident ho gaya, ayushman card chalega?", village_code=HARPHALA)
    assert r["understood"]["emergency"] is True and r["reply"]["hi"].startswith(SOS["hi"])


@pytest.mark.parametrize(
    "question", ["मुझे आयुष्मान कार्ड बनवाना है", "Ayushman card kaise banega?", "ayushman card kho gaya, kya karu?"]
)
def test_making_an_ayushman_card_is_for_the_chat(agent: DirectionsAgent, question: str) -> None:
    assert agent.ask(question, village_code=HARPHALA)["status"] == "not_directions"


@pytest.mark.parametrize(
    ("question", "need"),
    [
        ("Sotai gaon se sabse paas sarkari PHC kaunsa hai?", "doctor"),
        ("Where is the nearest government primary health centre?", "doctor"),
        ("सबसे पास सामुदायिक स्वास्थ्य केंद्र कहाँ है?", "hospital"),
        ("sabse paas CHC kaunsa hai?", "hospital"),
    ],
)
def test_naming_the_level_of_centre_sets_the_level_of_care(agent: DirectionsAgent, question: str, need: str) -> None:
    r = agent.ask(question, village_code=HARPHALA)  # "PHC" must not get a sub-centre
    assert r["understood"]["need"] == need and r["answer"]["facility"]["level"] not in ("SHC", "UNKNOWN")


def test_a_false_ayushman_claim_is_blocked(agent: DirectionsAgent) -> None:
    brain = FakeBrain("हाँ, Batra अस्पताल में आयुष्मान कार्ड चलता है।")
    r = agent.ask("Kya Batra Hospital mein Ayushman card chalta hai?", village_code=HARPHALA, brain=brain)
    assert r["brain"] == "rules" and "नहीं मिला" in r["reply"]["hi"]


def test_a_slow_model_never_keeps_the_patient_waiting(agent: DirectionsAgent, monkeypatch: pytest.MonkeyPatch) -> None:
    class SlowBrain(FakeBrain):
        def answer(self, question: str, context: Json, tools: dict[str, Tool]) -> Json:
            time.sleep(1)
            return super().answer(question, context, tools)

    monkeypatch.setattr(agent_module, "MODEL_DEADLINE_S", 0.1)
    started = time.monotonic()
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=SlowBrain("बल्लभगढ़ का अस्पताल।"))
    assert time.monotonic() - started < 0.9 and r["brain"] == "rules"
    assert r["reply"]["hi"] and any(s["kind"] == "model" and not s["ok"] for s in r["trace"])


@pytest.mark.parametrize(
    "invented",
    [
        "सर्वोदय अस्पताल जाइए।",  # a hospital the tools did not give
        "वहाँ 7 किलोमीटर है।",  # a number not in our data
        "पैरासिटामोल 500 mg लें।",  # a medicine dose
        "यह सुबह 9 बजे खुलता है।",  # a timing we do not have
        "फ़ोन करें 98765 43210।",  # a made-up phone
    ],
)
def test_an_invented_model_answer_is_blocked(agent: DirectionsAgent, invented: str) -> None:
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=FakeBrain(invented))
    assert r["brain"] == "rules" and invented not in r["reply"]["hi"]
    assert r["trace"][-1]["kind"] == "check" and r["trace"][-1]["ok"] is False


def test_a_model_failure_falls_back_to_our_answer(agent: DirectionsAgent) -> None:
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=FakeBrain("", fail=True))
    assert r["status"] == "ok" and r["brain"] == "rules"
    assert any(step["kind"] == "model" and not step["ok"] for step in r["trace"])


def test_the_model_never_sees_the_village(agent: DirectionsAgent) -> None:
    brain = FakeBrain("ठीक है।", calls=(("nearest_centre", "doctor"), ("route_to_centre", "FBD-072")))
    agent.ask("मैं हरफला से हूँ, डॉक्टर कहाँ है?", village_code=HARPHALA, brain=brain)
    shown = json.dumps(brain.seen, ensure_ascii=False)
    assert "हरफला" not in shown and "Harphala" not in shown and "[गाँव]" in shown
    assert '"lat"' not in shown and "stepsHi" not in shown


def test_the_checker_reads_only_what_the_tools_found(agent: DirectionsAgent) -> None:
    ctx = Context(village=HARPHALA, need="hospital", private=False, exclude=set())
    agent.tool_route(ctx, "FBD-084")
    assert agent.check("बी.के. सिविल अस्पताल 18 किमी दूर है, 108 पर फ़ोन करें।", ctx) == (True, "")
    assert agent.check("यह आयुष्मान भारत में है।", ctx) == (True, "")  # every government centre here is listed
    nothing = Context(village=HARPHALA, need="hospital", private=False, exclude=set())
    assert agent.check("यह आयुष्मान से जुड़ा है।", nothing)[1] == "PM-JAY claim not in our data"
    assert agent.check("x" * 800, ctx)[1] == "empty or too long"


def test_the_checker_does_not_confuse_centres_whose_names_differ_only_in_numbers(agent: DirectionsAgent) -> None:
    ctx = Context(village=HARPHALA, need="hospital", private=False, exclude=set())
    fru2 = agent.tool_route(ctx, "FBD-082")  # "सेक्टर 3 ... (FRU-2)"; FRU-1 is "सेक्टर 30 ... (FRU-1)"
    reply = f"{fru2['nameHi']} लगभग {fru2['distanceHi']} दूर है। फ़ोन नंबर: {fru2['phone']}।"
    assert agent.check(reply, ctx) == (True, "")
    assert agent.check(f"{reply} या बादशाह खान अस्पताल जाएँ।", ctx)[0] is False  # not looked up: still caught


# ---- the Gemini brain ----------------------------------------------------------------------------------------------


def gemini_reply(parts: list[Json]) -> Json:
    return {"candidates": [{"content": {"parts": parts}}]}


def test_gemini_calls_tools_then_answers() -> None:
    sent: list[tuple[str, str]] = []
    replies = [
        gemini_reply([{"functionCall": {"name": "nearest_centre", "args": {"need": "doctor"}}}]),
        gemini_reply([{"text": '```json\n{"hi": "सीकरी जाइए।", "en": "Go to Seekri."}\n```'}]),
    ]

    def post(url: str, body: Json, key: str, timeout: float) -> Json:
        sent.append((url, key))
        return replies.pop(0)

    used: list[str] = []
    tools: dict[str, Tool] = {"nearest_centre": lambda need: used.append(need) or {"status": "ok"}}
    out = GeminiBrain([(1, "key-1")], "gemini-test", post=post).answer("डॉक्टर कहाँ?", {}, tools)
    assert out == {"hi": "सीकरी जाइए।", "en": "Go to Seekri.", "calls": ["nearest_centre(doctor)"]}
    assert used == ["doctor"]
    assert sent[0] == (URL.format(model="gemini-test"), "key-1") and "key=" not in sent[0][0]


def test_gemini_tries_the_next_key_when_one_is_refused() -> None:
    keys: list[str] = []

    def post(url: str, body: Json, key: str, timeout: float) -> Json:
        keys.append(key)
        if key == "key-1":
            request = httpx.Request("POST", url)
            raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(429, request=request))
        return gemini_reply([{"text": '{"hi": "ठीक", "en": "ok"}'}])

    out = GeminiBrain([(1, "key-1"), (2, "key-2")], "m", post=post).answer("q", {}, {})
    assert out["hi"] == "ठीक" and keys == ["key-1", "key-2"]


def test_gemini_bad_replies_raise() -> None:
    with pytest.raises(ValueError, match="no JSON"):
        parse_reply("sorry")
    with pytest.raises(ValueError, match="no Hindi"):
        parse_reply('{"en": "only English"}')
    with pytest.raises(ValueError, match="no Gemini key"):
        GeminiBrain([], "m")


def test_the_model_is_off_unless_switched_on() -> None:
    reset_settings(make_settings(GEMINI_API_KEY="k"))
    assert directions_router.model_brain() is None
    reset_settings(make_settings(GEMINI_API_KEY="k", DIRECTIONS_GEMINI_ENABLED="true", GEMINI_MODEL="gemini-x"))
    brain = directions_router.model_brain()
    assert brain is not None and brain.model == "gemini-x" and brain.keys == [(1, "k")]
    reset_settings(make_settings(DIRECTIONS_GEMINI_ENABLED="true"))
    assert directions_router.model_brain() is None  # switched on but no key: the built-in brain


# ---- the routes ----------------------------------------------------------------------------------------------------

AUTH = {"authorization": "Bearer dev-token"}


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    async def no_limit(request: Any) -> None:
        return None

    monkeypatch.setattr(directions_router, "rate_limit", no_limit)
    from app.main import create_app  # app.main builds an app on import: only after the unit settings are in place

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_routes_need_a_login(client: httpx.AsyncClient) -> None:
    res = await client.get("/api/v1/directions/villages?query=harfla")
    assert res.status_code == 401


async def test_village_search_and_nearby_routes(client: httpx.AsyncClient) -> None:
    found = await client.get("/api/v1/directions/villages?query=harfla", headers=AUTH)
    assert found.status_code == 200 and found.json()["villages"][0]["code"] == HARPHALA
    near = await client.get(f"/api/v1/directions/nearby?villageCode={HARPHALA}", headers=AUTH)
    assert near.status_code == 200 and near.json()["facilities"]
    missing = await client.get("/api/v1/directions/nearby?villageCode=99999", headers=AUTH)
    assert missing.status_code == 404
    assert (await client.get("/api/v1/directions/villages?query=", headers=AUTH)).status_code == 400


async def test_directions_route(client: httpx.AsyncClient) -> None:
    res = await client.post("/api/v1/directions", headers=AUTH, json={"need": "emergency", "villageCode": HARPHALA})
    assert res.status_code == 200 and res.json()["textHi"].startswith(SOS["hi"])
    assert res.headers["content-type"] == "application/json; charset=utf-8"


@pytest.mark.parametrize(
    "body",
    [
        {"need": "surgery", "villageCode": HARPHALA},
        {"need": "doctor"},
        {"need": "doctor", "gps": {"lat": 200, "lon": 77}},
        {"need": "doctor", "villageCode": HARPHALA, "includePrivate": "yes"},
        ["not", "an", "object"],
    ],
)
async def test_directions_route_rejects_bad_bodies(client: httpx.AsyncClient, body: Any) -> None:
    res = await client.post("/api/v1/directions", headers=AUTH, json=body)
    assert res.status_code == 400


async def test_ask_route(client: httpx.AsyncClient) -> None:
    body = {"question": "इसका नंबर?", "villageCode": HARPHALA, "facilityId": "FBD-083", "need": "hospital"}
    res = await client.post("/api/v1/directions/ask", headers=AUTH, json=body)
    data = res.json()
    assert res.status_code == 200 and data["status"] == "ok" and data["brain"] == "rules"
    assert "92679 76577" in data["reply"]["hi"] and data["speak"]["hi"]
    assert data["followUps"] and data["trace"][0]["kind"] == "safety"


@pytest.mark.parametrize(
    "body",
    [
        {"question": ""},
        {"question": "x", "exclude": "FBD-083"},
        {"question": "x", "exclude": [1, 2]},
        {"question": "x", "need": "surgery"},
        {"question": 42},
    ],
)
async def test_ask_route_rejects_bad_bodies(client: httpx.AsyncClient, body: Json) -> None:
    res = await client.post("/api/v1/directions/ask", headers=AUTH, json=body)
    assert res.status_code == 400


# ---- the second safety check (Gemini can add 108, never remove it) -------------------------------------------------


class CheckingBrain(FakeBrain):
    """A model with the second safety check: says emergency or not, or fails, or is slow."""

    def __init__(self, emergency: bool | None, sign: tuple[str, str] = ("", ""), slow: float = 0.0) -> None:
        super().__init__("बल्लभगढ़ का अस्पताल।", calls=(("nearest_centre", "hospital"),))
        self.emergency, self.sign, self.slow = emergency, sign, slow
        self.checked: list[str] = []

    def emergency_check(self, question: str) -> Json:
        self.checked.append(question)
        time.sleep(self.slow)
        if self.emergency is None:
            raise TimeoutError("slow network")
        return {"emergency": self.emergency, "hi": self.sign[0], "en": self.sign[1]}


def test_the_ai_check_adds_108_when_the_rules_miss_it(agent: DirectionsAgent) -> None:
    brain = CheckingBrain(True, ("करंट लगना", "electric shock"))
    r = agent.ask("ladke ko current lag gaya", village_code=HARPHALA, brain=brain)
    assert brain.checked and r["status"] == "ok" and r["secondCheck"] == "emergency"
    assert r["reply"]["hi"].startswith(SOS["hi"].strip()) and r["understood"]["need"] == "emergency"
    assert r["brain"] == "rules"  # an emergency the rules missed gets our own checked answer, not a model draft
    assert r["trace"][0]["kind"] == "safety" and r["trace"][0]["ok"] is True  # the rules found nothing
    assert r["trace"][1]["ok"] is False and "करंट लगना" in r["trace"][1]["hi"] and "108" in r["trace"][1]["en"]
    assert level(agent, r) not in ("SHC", "PHC", "UNKNOWN")  # CHC or above, as for any emergency


def test_the_ai_check_never_removes_108(agent: DirectionsAgent) -> None:
    brain = CheckingBrain(False)
    r = agent.ask("papa ke seene mein dard ho raha hai", village_code=HARPHALA, brain=brain)
    assert r["understood"]["emergency"] is True and r["reply"]["hi"].startswith(SOS["hi"].strip())
    assert brain.checked == [] and "secondCheck" not in r  # the rules already said 108: nothing to ask


def test_the_ai_check_agrees_no_emergency(agent: DirectionsAgent) -> None:
    brain = CheckingBrain(False)
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=brain)
    assert r["secondCheck"] == "no emergency" and r["brain"] == "gemini"
    assert not r["reply"]["hi"].startswith(SOS["hi"].strip())
    assert r["trace"][1] == {
        "kind": "safety",
        "ok": True,
        "hi": "दूसरी जाँच (AI): आपातकाल नहीं",
        "en": "Second check (AI): no emergency",
    }


def test_a_failed_or_slow_ai_check_leaves_the_rules_answer(
    agent: DirectionsAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=CheckingBrain(None))
    assert r["secondCheck"] == "unavailable" and r["trace"][1]["ok"] is None and r["brain"] == "gemini"

    monkeypatch.setattr(agent_module, "SAFETY_DEADLINE_S", 0.1)
    started = time.monotonic()
    r = agent.ask("अस्पताल कहाँ है?", village_code=HARPHALA, brain=CheckingBrain(True, slow=1.0))
    assert time.monotonic() - started < 0.9 and r["secondCheck"] == "unavailable"
    assert not r["reply"]["hi"].startswith(SOS["hi"].strip())


def test_the_ai_check_also_covers_questions_for_the_chat(agent: DirectionsAgent) -> None:
    r = agent.ask("मुझे आयुष्मान कार्ड बनवाना है", village_code=HARPHALA, brain=CheckingBrain(False))
    assert r["status"] == "not_directions" and r["secondCheck"] == "no emergency"
    r = agent.ask("बच्चा नीला पड़ गया है", village_code=HARPHALA, brain=CheckingBrain(True, ("नीला पड़ना", "turning blue")))
    assert r["status"] == "ok" and r["reply"]["hi"].startswith(SOS["hi"].strip())


def test_the_model_sign_is_cleaned_before_it_is_shown(agent: DirectionsAgent) -> None:
    brain = CheckingBrain(True, ("<b>करंट</b> {लगना}" + "x" * 80, "shock<script>"))
    r = agent.ask("ladke ko current lag gaya", village_code=HARPHALA, brain=brain)
    step = r["trace"][1]
    assert "<" not in step["hi"] + step["en"] and "{" not in step["hi"] and len(r["understood"]["signs"][0]) <= 40


def test_gemini_emergency_check_reads_the_json_and_skips_thoughts() -> None:
    bodies: list[Json] = []

    def post(url: str, body: Json, key: str, timeout: float) -> Json:
        bodies.append(body)
        return gemini_reply(
            [
                {"text": '{"emergency": false}', "thought": True},
                {"text": '{"emergency": true, "sign_hi": "करंट लगना", "sign_en": "electric shock"}'},
            ]
        )

    out = GeminiBrain([(1, "key-1")], "m", post=post).emergency_check("ladke ko current lag gaya")
    assert out == {"emergency": True, "hi": "करंट लगना", "en": "electric shock"}
    assert bodies[0]["generationConfig"]["temperature"] == 0 and "tools" not in bodies[0]


def test_gemini_emergency_check_has_a_short_network_limit() -> None:
    limits: list[float] = []

    def post(url: str, body: Json, key: str, timeout: float) -> Json:
        limits.append(timeout)
        return gemini_reply([{"text": '{"emergency": false}'}] if "tools" not in body else [{"text": '{"hi": "ठीक"}'}])

    brain = GeminiBrain([(1, "key-1")], "m", timeout=10.0, post=post)
    brain.emergency_check("q")
    brain.answer("q", {}, {})
    assert limits == [3.0, 10.0]


@pytest.mark.parametrize("text", ["sorry", '{"emergency": "yes"}', '{"sign_hi": "x"}'])
def test_gemini_emergency_check_bad_replies_raise(text: str) -> None:
    def post(url: str, body: Json, key: str, timeout: float) -> Json:
        return gemini_reply([{"text": text}])

    with pytest.raises(ValueError):
        GeminiBrain([(1, "key-1")], "m", post=post).emergency_check("q")
