# Directions module (new, not part of the NestJS port)

Owner: Harish Kumar (facility geocoding). Code: `app/modules/directions/`. Data: `app/data/directions/`.
Tests: `tests/unit/test_directions.py`, `tests/unit/test_facility_coordinates.py`. Status: branch
`feature/hospital-services`, on top of `dev`, for Aditya's review.

The patient asks "where do I go, and how do I get there?". The answer names the nearest government centre of the
right level, the road distance and time by auto, up to five steps with landmarks, the road on a map, and the phone
number. An agent answers the patient's own words ("BK Civil kaise jaun?", "इसका नंबर?", "papa ko seene me dard").

The app (from 21 Dec 2026) shows the centre cards and opens the route in the patient's own Google Maps app. It does
not draw the road line or the steps, which the answer still carries.

This is a new feature, so it does not change any of the 97 ported operations. It adds 4 operations. Parity check 1
("97 operations served, none extra") will now list these 4 as extra, on purpose. They go into the contract as a v1.x
addition once agreed; they are not in the v1.0.2 corrections list, which is for the old backend's behaviour.

## Endpoints (prefix `/api/v1`, any signed-in user, `Authorization: Bearer …`)

| Method and path | Body or query | Answer |
|---|---|---|
| `GET /directions/villages` | `query` (1 to 60 characters), `limit` (1 to 10, default 6) | `{status: sure\|maybe\|ambiguous\|unknown, villages: [{code, name, nameHi, block, pilot, score}], best}` |
| `GET /directions/nearby` | `villageCode` | `{status, village, facilities: [{id, pmjayId, name, nameHi, level, kindHi, ownership, pmjay, phone, pointConfidence, roadKm, minutes, mode, distanceHi, distanceEn, timeHi, timeEn, hasLine}]}`, nearest by travel time first. 404 for an unknown village |
| `POST /directions/locate` | `{gps: {lat, lon, accuracy?}}` (in the body, never the URL; rounded to 3 decimals) | `{status: ok, village: {code, name, nameHi, block, pilot}, inside, others}` when the phone is inside a village boundary or within 1.5 km of a village centre; `{status: outside}` (the city, or far away) or `{status: rough}` (accuracy over 1500 m, e.g. Android's approximate location), with `village: null`. The app then measures road distances from that village |
| `POST /directions` | `{need: routine\|doctor\|hospital\|emergency, villageCode? \| villageText? \| gps?: {lat, lon, accuracy?}, facilityId?, includePrivate?}` | one answer: `status` (ok, ask, abstain), `facility`, distance and time, `steps` (at most 5), `routeLine`, `start`, `end`, `note`, `alternatives`, `textHi`/`textEn`, `confidence`, `reasons` |
| `POST /directions/ask` | `{question, villageCode?, facilityId?, need?, includePrivate?, exclude?: [ids]}` | `{status: ok\|ask\|need_village\|not_directions, reply: {hi, en}, speak: {hi, en}, understood, answer, followUps, brain: rules\|gemini, trace}`. Rate-limited like a chat turn |
| `GET /directions/gates` | `facilityId` | `{allowed: false}` for a patient or when saving is off; for a health worker `{allowed: true, landmarks, readings, people, confirmed, spreadM}` (`landmarks`: saving landmarks is on) |
| `POST /directions/gates` | `{facilityId, gps: {lat, lon, accuracy}}` (unrounded: the gate's position, saved on purpose) | `{saved: true, distanceM, readings, people, confirmed, spreadM}`; `{saved: false, reason: weak_gps, accuracyM}` over 30 m; `{saved: false, reason: too_far, distanceM}` over 5 km from the centre's point; 403 `GATE_SAVER_REQUIRED` for anyone else. Who: ASHA/ANM/CHO logins, and app logins listed in `DIRECTIONS_GATE_SAVERS`. Each reading is one CSV row in the facility-geocoding format (the saver only as a 12-character one-way code); "confirmed" = two different people within 30 m. Patients see nothing change until the data is checked and rebuilt |
| `POST /directions/gates/landmarks` | `{facilityId, said, save}`: what a health worker said is next to the gate ("बस अड्डे के सामने, मंदिर के पास") | `{saved: false, landmarks: [{labelHi, relationHi}]}` to check first; with `save: true`, `{saved: true, landmarks}` and one row each in the facility-geocoding `landmarks.csv` format; `{saved: false, reason: not_understood}` when no "<place> के सामने/के पास/के बगल में/के पीछे/के अंदर" (or "opposite/near/next to/behind/inside") is found. Fixed patterns, no model. Same who-may-save rule and 403 as the gate. Spoken to patients only after a person has looked and the data is rebuilt |

Bad input is a 400 in the backend's usual error envelope.

## How the agent works

safety screen → understand → tools → draft → check → answer.

1. **Safety, by rule, before any model.** The signs on Dr. Garima's list (questionnaire Q53, from the ASHA NCD
   module): chest pain, breathlessness, fainting, stroke signs (face, speech, one-sided weakness or numbness), sudden
   loss of vision, dizziness or a sudden fall, a sudden severe headache, and heart-attack pain in the jaw, arm, neck or
   back with sweating or nausea; also heavy bleeding, snake bite or poison, seizure, labour pain and accidents, in
   Hindi, Hinglish and English. When one is found, the answer starts with her emergency sentence (Q55): "This may be
   an emergency situation. Call an ambulance now (108 or 112) or go to the nearest hospital immediately. Please do not
   delay.", whatever a model says. Naming a disease is not a sign (Q50): "heart attack ka ilaj kahan hota hai?" gets
   the nearest hospital without the 108 line; "papa ko heart attack aaya hai" is an emergency, but "a heart attack
   last year" is not. A headache needs the word "sudden" (her sign is a sudden severe headache), and a sign that comes
   and goes ("चलने पर साँस फूल जाती है", "पैर सुन्न हो जाता है बैठने से") goes to a doctor unless it is happening now.
   The rules read a plain copy of the question: Hindi without nukta or chandrabindu (as most people type it), English
   words that speech-to-text writes in Devanagari turned back into English ("चेस्ट में पेन", "ब्रीदिंग प्रॉब्लम"), and
   typed shortcuts spelt out ("nhi", "rha"). Tested on 377 questions (`tests/fixtures/directions_safety_bank.json`,
   built by `facility-geocoding/eval/build_safety_bank.py`): all 252 emergencies caught and none of the 98 look-alikes
   flagged; also 66 of them spoken and transcribed by Sarvam (52 of 53 emergencies caught; the miss was "डिज़ीनेस"
   heard as "बिज़ीनेस").

   **Second safety check (AI), when Gemini is on.** Beside the answer, Gemini is asked one thing about the masked
   question: is this an emergency happening now (`SAFETY` in `gemini.py`: her list, plus anything as clearly
   dangerous, such as drowning, electric shock, serious burns or a child who is blue or floppy). 108 if the rules OR
   the AI say so: the AI can add 108, never remove it, and is not asked when the rules already found a sign. When only
   the AI found it, the answer is our own checked emergency answer (108 line + nearest CHC or above), not a model
   draft. Past 6 s (`SAFETY_DEADLINE_S`; 3 s per key on the network) or on any error, the rules' check stands. The
   trace shows it ("दूसरी जाँच (AI): …"); the model's name for the sign is cleaned and shown only there.
   Measured on 15 Dec 2026 (`facility-geocoding/scripts/score_ai_safety.py`) with 70 new questions written before
   checking the rules and never used to tune them: of 35 signs on her list said in new ways, the rules alone caught
   18 and rules + AI all 35; of 15 dangers not on her list, rules 2, rules + AI 15; of 20 look-alikes, no false alarm
   from the AI. So the 377-question result above is partly fitted to how those questions were written. On the 377
   questions rules + AI caught all 252 emergencies; the AI added 108 to 6 of the 125 non-emergencies, all borderline
   and for Dr. Garima to rule on: "sar phat raha hai dard se" (4 spellings; her sign needs "sudden") and a low sugar
   alone ("sugar 60 hai", "शुगर बहुत कम हो गई है"; the ASHA module says a doctor). When it answered, the AI never
   said "no" to an emergency. Through the full agent, one question at a time: 66 of the 70 right; 3 of 49 AI
   checks timed out, and the rules alone missed those 3 emergencies, so the rules still matter when the network is
   slow.
2. **Understand.** The need, which sets the level of care (routine → any centre, doctor → PHC or above,
   hospital/emergency → CHC or above). High or low sugar (in words, or a reading over 140 or under 70 mg/dl, in
   digits or said in words: "शुगर साढ़े तीन सौ", "sugar do sau", "two fifty") is a doctor: the ASHA NCD module sends a
   random sugar over 140 to the medical officer. The topic (the way, distance, phone, timing, cost, services, another centre, Ayushman).
   A centre the patient names ("BK Civil", "Kurali CHC"). The village, if the patient says it ("मैं मोहना से हूँ");
   otherwise the app's village.
3. **Tools.** These come from the directions service itself: the nearest centre for a need, the next centre not
   shown yet, the way to one centre, and a centre's details.
   **Ayushman (PM-JAY).** Answered from the official Faridabad list of empanelled hospitals as on 3 Aug 2026
   (questionnaire Q44), never from memory: "Kya Batra Hospital mein Ayushman card chalta hai?" → "not found on the
   official list (3 Aug 2026); call the Ayushman helpline 14555 to be sure"; "Amrita mein?" → yes, on the list;
   "kaun se private hospital Ayushman lete hain?" → the three nearest on the list, by road, with distance. An eye
   centre is named only for an eye question. In an emergency the 108 answer comes first. In a side-by-side test,
   plain Gemini and Gemini with Google Search both said Ayushman is accepted at hospitals that are not on the list;
   the checker blocks such a claim (`facility-geocoding/scripts/compare_with_plain_gemini.py`).
4. **Draft.** The built-in brain says the facts plainly. With `DIRECTIONS_GEMINI_ENABLED=true` and a Gemini key,
   Gemini writes the answer with the same tools (function calling).
5. **Check.** Every number, phone and place in a model's answer must come from what the tools returned. The check
   also blocks medicine doses, and a PM-JAY claim the data does not support. If the check fails, or the model is slow
   or down, the patient gets the built-in answer and the trace says why.
6. **Honest about gaps.** Timings, fees and services are not in the data yet. The answer says so and gives the
   centre's number.

**The conversation is kept by the app, not on the server.** Each question carries the centre being talked about
(`facilityId`), the `need`, and the centres already shown (`exclude`). So "इसका नंबर?" and "कोई और?" asked twice
work, and no chat is stored. `understood.facilityId` in the answer is the centre to talk about next.

**Voice.** `speak` is the reply written for text-to-speech: phone numbers digit by digit ("9 8 9 9 6, 9 2 2 5 9")
and "किमी" written out as "किलोमीटर". The app sends it to the existing `/voice/tts`.

## Privacy

- No external call, except Gemini when it is switched on. Gemini gets the question with village names masked
  ("[गाँव]") and the centres' facts. It never gets the village, a GPS point, the route steps or the patient.
- The Gemini key goes in the `x-goog-api-key` header, never in the URL. The next key slot is tried on 429/5xx or a
  timeout, as in the chat.
- Logs hold only the status, the brain used and the emergency flag. They never hold the question, village or place.
  Village search is a GET with the village name in the query, so uvicorn must run with `--no-access-log`, as the
  Dockerfile already does.
- A GPS point is used only to find the village, and is not stored.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DIRECTIONS_GEMINI_ENABLED` | `false` | let the agent ask Gemini (the answer and the second safety check); uses `GEMINI_API_KEY`/`GEMINI_API_KEY_1..4`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_MS` |
| `DIRECTIONS_GATE_FILE` | unset (saving off) | CSV file for health workers' gate readings (`raw/field/gate_points_app.csv` in facility-geocoding is what the points build reads). A file on one server is for a pilot; production needs shared storage |
| `DIRECTIONS_GATE_SAVERS` | empty | app logins (mobile user ids, comma-separated) that may save gates besides health workers: a pilot field team |
| `DIRECTIONS_LANDMARK_FILE` | `landmarks_app.csv` next to `DIRECTIONS_GATE_FILE` | where landmarks said at a gate are written; off when neither is set |

Everything else works with no setting and no network.

## Data (built offline in the facility-geocoding project)

- `directions_bundle.json` (15 MB, built 17 Dec 2026): 192 villages (Faridabad, 3 pilot villages), 144 village
  boundaries, 101 centres with their level, phone, point and confidence, road distances and times from 177 villages
  to the centres around them (36 to 89 each), checked landmarks, and route hints.
  Phones of PM-JAY hospitals come from the PM-JAY list of empanelled hospitals for Faridabad as on 3 Aug 2026, the
  source Dr. Garima named (Q44); two private hospitals that are no longer on it are left out.
- `route_lines.json` (15.5 MB, built 17 Dec 2026): the road line of each village-centre pair (15,821 lines, a point
  about every 15 m). Pilot pairs come from the OSRM server (15 Dec); every other pair was routed on our laptop over the
  same OpenStreetMap roads (facility-geocoding `build_all_routes.py`, 17 Dec). Sent in each directions answer.
- `services.json` (36 KB): which services each centre offers, and when. Only from Dr. Garima's list ("Fairdabad -
  Ballabhgarh facilities and services - Draft.xlsx", received 23 Dec 2026): 22 kinds of service at 15 centres. A centre
  she does not list offers no service in the app. Built by facility-geocoding
  `scripts/build_services_from_field_list.py`.
- `pmjay_ids.json`: centre id → PM-JAY hospital id, so the app can match the hospital cards.

Updating the data means replacing these files: no code change.

Location grades: A gate GPS, B OpenStreetMap match, C 2019 government (NIN) point inside its own village, D only the
village, town, sector or road is known, "-" no point (not offered). On 15 Dec 2026 there were no A points: 21 B, 28 C,
42 D, 12 none. That day 10 centres with no point (FRU-1 Sector 30, FRU-2 Sector 3, UHC Mewla Maharajpur,
UHC SGM Nagar and 6 private hospitals) were placed at the sector or road their official address names (grade D).
Distances for every other pair did not change. A gate pin from the three most-used centres (Ballabgarh SDH, CHC Kurali,
PHC Seekri) would make most pilot answers grade A.

## Speed

The data is read once per process (about 0.4 s for the two 15 MB files). After that an answer takes about 1 ms
(measured 23 Dec 2026 on the laptop, rules only, without Gemini). Answers still run in a worker thread
(`asyncio.to_thread`), so they never block the event loop. The name keys are cached.

## Checks run (23 Dec 2026, Windows laptop, on top of `dev` 824ba16)

- `ruff check .`, `ruff format --check .` and `mypy app` (strict): clean.
- `pytest tests/unit`, as the CI/CD pipeline runs it: 10,931 passed (with `tzdata` installed; without it, the same 23
  time-zone tests in `test_group1.py` fail on Windows as on `dev`). Directions and facility coordinates: 200 passed.
- The same requests to this branch and to the code before it moved onto `dev`: identical answers (village search,
  nearby centres, locate, directions for all 4 needs, the hospitals list).
- 14 Dec: the same 50 scorecard questions through the original agent and this module: 48 identical. The other 2 add "एक
  और विकल्प:" ("another option") on purpose. Directions answers for the 3 pilot villages and all 4 needs: identical.

## Decisions

Kept here because the shared `docs/decisions.md` was removed with the NestJS code (23 Dec 2026).

| Date | Decision | Approved by |
|---|---|---|
| 2026-12-14 | **Directions module added (new feature, not a port):** 4 operations under `/directions` (village search, nearby centres, directions, agent), data in `app/data/directions`, model off by default (`DIRECTIONS_GEMINI_ENABLED`). No change to the 97 ported operations. Details: docs/directions.md | Harish (Manoj approved no Google Maps, 14 Dec); pending Aditya's review |
| 2026-12-15 | **Stored facility coordinates and nearest first.** Coordinates are stored once in the Faridabad directory (`app/data/facility-directories/…pmjay-facilities.json`, from the facility geocoding: OpenStreetMap, NIN 2019, Survey of India; no paid map service, nothing looked up per request). 36 of 41 placed: `location.accuracy` PLACE (22, the facility itself) or AREA (14, only its village, sector or road: distance approximate); 5 stay null. `GET /patient/facilities` takes optional `latitude` and `longitude` (rounded to 3 decimals, about 100 m) and then lists nearest first by straight-line distance (`matchType: NEAREST`); without them, or when the position is more than 50 km from every facility (travelling, or a demo elsewhere), the response is as before. New optional fields per facility: `latitude`, `longitude`, `locationAccuracy`. To add to the contract's optional-field list. Road directions come later | Manoj (meeting 15 Dec); Aditya to review |
| 2026-12-15 | **Second safety check by Gemini (directions agent), separate commit, can be dropped.** With `DIRECTIONS_GEMINI_ENABLED=true`, a question the rules did not flag is also checked by Gemini for an emergency happening now; 108 if either says so (the AI can only add 108; our own checked emergency answer is used; 6 s limit, then the rules' check stands). Why: on 70 new questions the rules alone caught 18 of 35 listed signs said in new ways and 2 of 15 dangers not on Dr. Garima's list; rules + AI caught all 50, no AI false alarm on 20 look-alikes. Open for Dr. Garima: 6 borderline cases the AI flags ("sar phat raha hai dard se", a low sugar number alone) and the outside-list dangers. Outside the geocoding scope | Harish (15 Dec); for Manoj to decide, Aditya to review |
| 2026-12-15 | **The phone's village gives the distances (`POST /directions/locate`).** One place for all distances on the Hospitals tab: the village the patient chose, else the village the phone is in (official boundary, or within 1.5 km of a village centre; not in the city, not with a rough position), else straight-line from the phone. A chosen village is never switched without asking; the phone's village is not stored. Cards show the road distance; the travel time (an estimate for a shared auto or tempo) only inside the directions. The app asks Android for precise or approximate location (the patient chooses) and sends only a position rounded to about 100 m | Harish (15 Dec); Aditya to review |
