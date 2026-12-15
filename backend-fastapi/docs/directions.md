# Directions module (new, not part of the NestJS port)

Owner: Harish Kumar (facility geocoding). Code: `app/modules/directions/`. Data: `app/data/directions/`.
Tests: `tests/unit/test_directions.py`. Status: local branch `feature/directions-module`, for Aditya's review.

The patient asks "where do I go, and how do I get there?". The answer names the nearest government centre of the
right level, the road distance and time by auto, up to five steps with landmarks, the road on a map, and the phone
number. An agent answers the patient's own words ("BK Civil kaise jaun?", "इसका नंबर?", "papa ko seene me dard").

This is a new feature, so it does not change any of the 97 ported operations. It adds 4 operations. Parity check 1
("97 operations served, none extra") will now list these 4 as extra, on purpose. They go into the contract as a v1.x
addition once agreed; they are not in the v1.0.2 corrections list, which is for the old backend's behaviour.

## Endpoints (prefix `/api/v1`, any signed-in user, `Authorization: Bearer …`)

| Method and path | Body or query | Answer |
|---|---|---|
| `GET /directions/villages` | `query` (1 to 60 characters), `limit` (1 to 10, default 6) | `{status: sure\|maybe\|ambiguous\|unknown, villages: [{code, name, nameHi, block, pilot, score}], best}` |
| `GET /directions/nearby` | `villageCode` | `{status, village, facilities: [{id, pmjayId, name, nameHi, level, kindHi, ownership, pmjay, phone, pointConfidence, roadKm, minutes, mode, distanceHi, distanceEn, timeHi, timeEn, hasLine}]}`, nearest by travel time first. 404 for an unknown village |
| `POST /directions` | `{need: routine\|doctor\|hospital\|emergency, villageCode? \| villageText? \| gps?: {lat, lon, accuracy?}, facilityId?, includePrivate?}` | one answer: `status` (ok, ask, abstain), `facility`, distance and time, `steps` (at most 5), `routeLine`, `start`, `end`, `note`, `alternatives`, `textHi`/`textEn`, `confidence`, `reasons` |
| `POST /directions/ask` | `{question, villageCode?, facilityId?, need?, includePrivate?, exclude?: [ids]}` | `{status: ok\|ask\|need_village\|not_directions, reply: {hi, en}, speak: {hi, en}, understood, answer, followUps, brain: rules\|gemini, trace}`. Rate-limited like a chat turn |

Bad input is a 400 in the backend's usual error envelope.

## How the agent works

safety screen → understand → tools → draft → check → answer.

1. **Safety, by rule, before any model.** Chest pain, breathlessness, fainting, stroke signs, heavy bleeding, snake
   bite or poison, seizure, labour pain and accidents, in Hindi, Hinglish and English. When one is found, the answer
   starts with "call 108", whatever a model says.
2. **Understand.** The need, which sets the level of care (routine → any centre, doctor → PHC or above,
   hospital/emergency → CHC or above). The topic (the way, distance, phone, timing, cost, services, another centre).
   A centre the patient names ("BK Civil", "Kurali CHC"). The village, if the patient says it ("मैं मोहना से हूँ");
   otherwise the app's village.
3. **Tools.** These come from the directions service itself: the nearest centre for a need, the next centre not
   shown yet, the way to one centre, and a centre's details.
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
| `DIRECTIONS_GEMINI_ENABLED` | `false` | let the agent ask Gemini; uses `GEMINI_API_KEY`/`GEMINI_API_KEY_1..4`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_MS` |

Everything else works with no setting and no network.

## Data (built offline in the facility-geocoding project)

- `directions_bundle.json` (0.9 MB): 192 villages (Faridabad, 3 pilot villages), 103 centres with their level,
  phone, point and confidence, road distances and times, village boundaries, checked landmarks, and route hints.
- `route_lines.json` (0.3 MB): the road line drawn on the map, for each pilot village and centre.
- `pmjay_ids.json`: centre id → PM-JAY hospital id, so the app can match the hospital cards.

Updating the data means replacing these files: no code change.

Location grades: A gate GPS, B OpenStreetMap match, C 2019 government (NIN) point inside its own village, D only the
village, town, sector or road is known, "-" no point (not offered). On 15 Dec 2026 there were no A points: 21 B, 28 C,
42 D, 12 none. That day 10 centres with no point (FRU-1 Sector 30, FRU-2 Sector 3, UHC Mewla Maharajpur,
UHC SGM Nagar and 6 private hospitals) were placed at the sector or road their official address names (grade D).
Distances for every other pair did not change. A gate pin from the three most-used centres (Ballabgarh SDH, CHC Kurali,
PHC Seekri) would make most pilot answers grade A.

## Speed

The data is read once per process (about 50 ms). An answer is 30 to 100 ms of name matching, so it runs in a
worker thread (`asyncio.to_thread`) and never blocks the event loop. The name keys are cached.

## Checks run (14 Dec 2026, Windows laptop)

- `ruff check .`, `ruff format --check .` and `mypy app` (strict): clean.
- `tests/unit/test_directions.py`: 55 passed (15 Dec 2026, after the data update).
- The whole unit suite: 10,735 passed. 38 failed only because this laptop has no `tzdata` and no `../Backend`
  fixtures; none of them touches directions.
- The same 50 scorecard questions through the original agent and this module: 48 identical. The other 2 add "एक और
  विकल्प:" ("another option") on purpose. Directions answers for the 3 pilot villages and all 4 needs: identical.
