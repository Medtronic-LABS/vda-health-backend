# Prescription photos with the privacy gateway (`app/modules/rx`)

A patient photographs the OPD card; the photo is checked, patient details are hidden **on this server** (local OCR,
nothing sent out), only the **masked copy** is read by Gemini (two readings), Dr. Garima's rules turn each line into
reminders, and an ANM/MO checks everything on the review screen before the plan is approved.

The module is kept **separate from the existing prescription feature** (`app/modules/prescriptions`, its table,
routes, the mobile app and vda-ui are untouched):

| | |
|---|---|
| Switch | `RX_ENABLED=true`; otherwise every route answers 404 |
| Tables | its own `rx_*` tables, created by the module on first use (`schema.py`), not by Alembic: the Alembic chain must keep matching the NestJS schema (`tests/integration/test_alembic_baseline.py`) |
| Sign-in | its own staff accounts and patient accounts (mobile number + MPIN) (`auth.py`), not `DEV_AUTH_*` tokens or the app's existing mobile login |
| Gemini key | `RX_GEMINI_API_KEY` (its own key); originals are never sent |
| Changes outside the module | `app/main.py` (router registered), `Dockerfile` (OCR models downloaded at build, `libglib2.0-0`), `pyproject.toml` / `uv.lock` (`rapidocr`, `opencv-python-headless`), `.env.example` |

Removing it: set `RX_ENABLED=false` (immediate), or delete the folder, the two lines in `app/main.py` and the
Dockerfile step, and drop the `rx_*` tables.

## Setting it up on a server

1. In `.env`: `RX_ENABLED=true`, `RX_GEMINI_API_KEY=<paid key>`, `RX_AUTH_SECRET=<openssl rand -hex 32>`.
2. Deploy as usual (`docker compose up -d --no-deps --build app`). No migration to run.
3. Create the first admin (asks for the password twice; it is never printed):
   `docker compose exec app python -m app.modules.rx.accounts add --login <name> --name "<Full name>" --role admin`
4. Open `https://<host>/api/v1/rx/review`, sign in, and add ANMs / MOs in the **Staff** tab. Patients sign up
   themselves in the app; they appear in the **Patients** tab.

Photos up to 15 MB are accepted: the web server in front (nginx) must allow that body size on `/api/v1/rx/uploads`
(`client_max_body_size`).

## Pages and routes (all under `/api/v1`)

| Route | Who | What |
|---|---|---|
| `GET /rx/review` | staff | review screen; tabs Patients, Staff and Log (admins) |
| `POST /rx/auth/login`, `GET /rx/auth/me`, `POST /rx/auth/password` | staff | sign in (token in `X-Rx-Auth`), who am I, change own password |
| `POST /rx/patient/signup`, `POST /rx/patient/login` | patient (app) | mobile number + name + MPIN / mobile number + MPIN; returns a token (30 days) |
| `GET /rx/patient/me`, `POST /rx/patient/mpin` | patient | who am I; change MPIN |
| `POST /rx/uploads` | patient (`Authorization: Bearer`) or staff (`X-Rx-Auth` + `patient_id`, testing) | form field `photo`; quality check, then queued |
| `GET /rx/patient/prescriptions` | patient | own last 20 photos and their state (no prescription data) |
| `/rx/admin/prescriptions[...]` | staff | list, detail, photo, line and follow-up edits, approve / verify / reject / clearer photo, masking problem |
| `GET /rx/admin/medicines?q=` | staff | close names from the official medicine lists |
| `/rx/admin/patients[...]` | staff | registered patients; reset a forgotten MPIN (new one shown once); turn an account off / on |
| `/rx/admin/staff[...]`, `GET /rx/admin/events` | admin | accounts (add, turn off, reset password, role), audit log |

Errors come back as `{"detail": "..."}` from the module itself (the backend's error body replaces messages with a
generic patient-safe one).

## Sign-in

- **Staff:** personal accounts (bcrypt). A token signed with `RX_AUTH_SECRET`, valid 12 hours, kept only for the browser
  tab. 5 wrong passwords lock the account for 15 minutes; 20 attempts per address in 15 minutes. Turning an account
  off, or resetting / changing its password, signs it out everywhere. "Approved by" is the signed-in person.
- **Patients** (2026-12-28; the earlier staff-made upload links were a demo and are removed): they sign up in the app
  with their mobile number, name and a 4- or 6-digit MPIN, stored only as a bcrypt hash. Trivial MPINs (1111, 1234,
  4321 ...) are refused. Token signed with `RX_AUTH_SECRET`, valid 30 days, sent as `Authorization: Bearer <token>`.
  5 wrong MPINs lock the account for 15 minutes; 20 sign-ins and 10 new accounts per address in 15 minutes / an hour.
  Staff reset a forgotten MPIN or turn an account off (both sign the patient out everywhere). At most
  `RX_UPLOADS_PER_DAY` (5) photos per patient per day. The patient side never returns prescription data.
- Name and mobile number are stored in `rx_patients` for staff only; never sent to the AI; the audit log keeps only the
  last 4 digits.

## Processing

One background task per process (started by the first request to the module) takes uploads one at a time: masking
(`privacy/`), the two readings (`read.py`, main reading with high thinking + a check reading without), the AI's own
schedule as a cross-check and name suggestions, the rules (`rules.py`), the confidence of each name (95 / 91 / 60,
`read.confidence`). Slow steps run in a worker thread. A prescription interrupted by a restart is processed again.
If the gateway is not sure a photo is safely masked, nothing goes to the AI (`not_sent`) and staff type the lines.

Memory measured locally: about 95 MB idle, about 285 MB once the OCR models are loaded (first photo onwards).

## Notes, food and units (2026-12-28)

- **Notes besides medicines** are shown on the review screen as written (Hindi stays Hindi): referrals in a red card
  at the top, tests and advice as cards below (`notes` in `GET /rx/admin/prescriptions/{id}`, from the reading). Until
  then only follow-ups were shown, so referrals such as "आज जिला अस्पताल जाएं" never reached the ANM. **A card with a
  referral can be approved only after "Told the patient" is ticked** (`referrals_told` on approve / verify; refused with
  a message otherwise; recorded in the audit log).
- **"With food"** is a fifth food option ("with food", "with meals", "खाने के साथ", "भोजन के साथ"); the written text wins
  over the reader's field. The patient-facing reminder wording for it needs Dr. Garima's sign-off.
- Rules: insulin "10 Unit" -> 10 units (dose unit `unit`); "1/2" or "½" -> half a tablet; "1 x 1 x 1 - 5 days" keeps
  5 days (the "x 1" is part of the dose pattern); "Aft food" -> after food. No change on the 294 rule runs over the
  AIIMS answer keys (sets 1 and 2).

## Moving the review screen to the admin site later

All API calls in `static/review.html` go through one setting, `RX_API` (default `/api/v1/rx`). If the screen is later served by the admin site
(vda-ui; plan: `docs/analysis/notes/2026-12-28-rx-screens-into-vda-ui.md` in the working directory), set
`window.RX_CONFIG = { apiBase: "https://<backend>/api/v1/rx" }` before the page script. Until vda-ui has CI/CD, the
backend keeps serving `/rx/review` (a copy is in vda-ui `public/rx/`; change both until then).

## Origin and checks

The privacy gateway, reader, rules and medicine lists come from the Sehat Saathi prescription POC. On moving them
here they were compared with the POC on 96 sample photos (masking decision, report and masked image), 205 answer-key
lines (rules), 187 names and the confidence table: identical, also with this backend's onnxruntime 1.26. AI prompts
and OCR patterns are unchanged (hence the E501 exceptions in `pyproject.toml`). Unit tests: `tests/unit/test_rx_module.py`
(synthetic images only, no network or database).

Patient-facing texts returned by the patient APIs (e.g. "Too many photos today") are drafts that need Dr. Garima's
sign-off (Hindi and English must say the same thing); the app shows its own wording.
