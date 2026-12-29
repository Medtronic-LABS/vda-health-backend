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
| Sign-in | its own staff accounts, and the **only patient sign-in for the app** (mobile number + MPIN, `auth.py`); chat, directions and schemes accept the same token (`profile.py`) |
| Gemini key | `RX_GEMINI_API_KEY` (its own key); originals are never sent |
| Changes outside the module | `app/main.py` (router registered; reminder clock started / stopped in the lifespan), `app/core/security/identity.py` (an rx patient token is passed to `profile.host_identity`), `Dockerfile` (OCR models downloaded at build, `libglib2.0-0`), `pyproject.toml` / `uv.lock` (`rapidocr`, `opencv-python-headless`), `.env.example` |

Removing it: set `RX_ENABLED=false` (immediate), or delete the folder, the lines in `app/main.py` and the
Dockerfile step, and drop the `rx_*` tables.

## Setting it up on a server

1. In `.env`: `RX_ENABLED=true`, `RX_GEMINI_API_KEY=<paid key>`, `RX_AUTH_SECRET=<openssl rand -hex 32>`.
2. Deploy as usual (`docker compose up -d --no-deps --build app`). No migration to run.
3. Create the first admin (asks for the password twice; it is never printed):
   `docker compose exec app python -m app.modules.rx.accounts add --login <name> --name "<Full name>" --role admin`
4. Open `https://<host>/api/v1/rx/review`, sign in, and add ANMs / MOs in the **Staff** tab (an admin cannot review
   prescriptions: the ANMs and MOs need their own HCP accounts). Patients sign up
   themselves in the app; they appear in the **Patients** tab.

Photos up to 15 MB are accepted: the web server in front (nginx) must allow that body size on `/api/v1/rx/uploads`
(`client_max_body_size`).

## Pages and routes (all under `/api/v1`)

| Route | Who | What |
|---|---|---|
| `GET /rx/review` | staff | review screen: HCPs see Review and Patients; admins see Patients, Staff and Log |
| `POST /rx/auth/login`, `GET /rx/auth/me`, `POST /rx/auth/password` | staff | sign in (token in `X-Rx-Auth`), who am I, change own password |
| `POST /rx/patient/signup`, `POST /rx/patient/login` | patient (app) | mobile number + name + MPIN + profile (age, gender, district, optional state, language, ABHA number) / mobile number + MPIN; returns a token (30 days) |
| `GET /rx/patient/me`, `POST /rx/patient/profile`, `POST /rx/patient/mpin` | patient | who am I with the profile; change name / profile fields; change MPIN |
| `POST /rx/uploads` | patient (`Authorization: Bearer`) or HCP (`X-Rx-Auth` + `patient_id`, testing) | form field `photo`; quality check, then queued |
| `GET /rx/patient/prescriptions[/{id}]` | patient | own last 20 photos (or one): state, the nurse's note when rejected / clearer photo asked, `active` = current plan |
| `GET /rx/patient/plan`, `GET /rx/patient/today` | patient | current plan (approved medicines, as-needed, visits / tests, reminder times); today's doses per time of day with answers |
| `POST /rx/patient/reminder-times` | patient | `{"times": {"morning": "07:30"}}`: the patient's own times (only those sent change) |
| `POST /rx/patient/dose`, `POST /rx/patient/dose/slot` | patient | answer one medicine; answer a whole time of day (`notification_id` makes a repeat change nothing) |
| `POST /rx/patient/visit` | patient | "Did you go?" yes / no |
| `POST /rx/patient/devices`, `DELETE /rx/patient/devices[/{token}]` | patient | register this phone's FCM token (+ language) / remove on sign-out |
| `/rx/admin/prescriptions[...]` | HCP | list, detail, photo, line and follow-up edits, approve / verify / reject / clearer photo, masking problem |
| `GET /rx/admin/medicines?q=` | HCP | close names from the official medicine lists |
| `/rx/admin/patients[...]` | both / admin | registered patients and reset a forgotten MPIN (new one shown once): both roles; turn an account off / on: admin |
| `GET /rx/admin/notifications?patient_id=` | admin | what the server sent or would have sent (status per notification) |
| `/rx/admin/staff[...]`, `GET /rx/admin/events` | admin | accounts (add, turn off, reset password, role), audit log |

Errors come back as `{"detail": "..."}` from the module itself (the backend's error body replaces messages with a
generic patient-safe one).

## Sign-in

- **Two staff roles** (2026-12-28): **HCP** (health care provider: ANMs and MOs, each with a personal account) review
  prescriptions; **admins** manage staff and patient accounts and read the audit and notification logs, and cannot
  review. Both see the patient list and can reset a forgotten MPIN. The server checks the role on every call (403
  otherwise); the screen shows each role only its own tabs. Accounts made with the earlier roles `anm` / `mo` become
  `hcp` automatically on start (`schema.py`). "Approved by" shows the person's name.
- **Staff:** personal accounts (bcrypt). A token signed with `RX_AUTH_SECRET`, valid 12 hours, kept only for the browser
  tab. 5 wrong passwords lock the account for 15 minutes; 20 attempts per address in 15 minutes. Turning an account
  off, or resetting / changing its password, signs it out everywhere. "Approved by" is the signed-in person.
- **Patients** (2026-12-28; the earlier staff-made upload links were a demo and are removed): they sign up in the app
  with their mobile number, name and a 4- or 6-digit MPIN, stored only as a bcrypt hash. Trivial MPINs (1111, 1234,
  4321 ...) are refused. Token signed with `RX_AUTH_SECRET`, valid 30 days, sent as `Authorization: Bearer <token>`.
  5 wrong MPINs lock the account for 15 minutes; per network address, 20 FAILED sign-ins in 15 minutes (successful
  ones do not count: a clinic shares one Wi-Fi) and `RX_SIGNUPS_PER_HOUR` (30) new accounts an hour.
  Staff reset a forgotten MPIN (HCPs or admins) or an admin turns an account off (both sign the patient out
  everywhere). At most
  `RX_UPLOADS_PER_DAY` (5) photos per patient per day. The patient side never returns prescription data.
- **One sign-in for the whole app** (2026-12-28, user: "only one type of auth: MPIN"). The profile is stored in the
  backend's existing patient table (`mobile_users`), linked from `rx_patients.mobile_user_id`, because chat
  (`/sessions`), directions and schemes read it there (district: hospital list, language: reply language, state:
  schemes). `app/core/security/identity.py` passes a token of type `rx-patient` to `profile.host_identity`, which
  answers as the linked patient, so those endpoints (and `GET /auth/profile`) accept the MPIN token. The linked row's
  PIN is unusable, so `/auth/login` cannot sign these patients in, and `/auth/signup` refuses their number. Patients
  who signed up before profiles get `profile_complete: false` from `/me` and 401 from chat / directions / schemes
  until they send the profile once (`POST /rx/patient/profile`). Validation: age 1-120; gender male / female /
  other; district required; state default `RX_DEFAULT_STATE` (Haryana); language hi / en / ta / kn (default hi);
  ABHA number optional, 14 digits, stored as XX-XXXX-XXXX-XXXX and never written to the audit log. A number already
  registered through the older `/auth/signup` cannot sign up here (409), so nobody gets another person's chats.
- Name and mobile number are stored in `rx_patients` for staff only; never sent to the AI; the audit log keeps only the
  last 4 digits.

## Processing

One background task per process (started by the first request to the module) takes uploads one at a time: masking
(`privacy/`), the two readings (`read.py`, main reading with high thinking + a check reading without), the AI's own
schedule as a cross-check and name suggestions, the rules (`rules.py`), the confidence of each name (95 / 91 / 60,
`read.confidence`). Slow steps run in a worker thread. A prescription interrupted by a restart is processed again.
If the gateway is not sure a photo is safely masked, nothing goes to the AI (`not_sent`) and staff type the lines.
AIIMS cards are masked by position since 2026-12-29: everything above the prescription is blacked out (the
`privacy/body.py` method), not just the Name / Address rows found by OCR. Label masking depends on OCR reading the
handwriting on the name row (and a close printed row can cut its band short); masking by position does not. Lower down only lines that look like identity are blacked out (from the first identity word
to the right edge, stopping before a medicine on the same rows; on a medicine line only the identity words); a
medicine line or a doctor's name never counts as the patient's identity unless it holds a mobile number or the
patient's own details. A card is held back (staff type it) if an identity block is taller than 2.5 lines or if a bar
covers more than 15% of any medicine line found on the photo (`medicine_hidden`, measured on the pixels). Result on
the 50 sample cards: 48 sent, 2 held back (`medicine_hidden`), no patient detail readable and no medicine line hidden
on any card sent. Label masking is kept behind `photo.LABELS_FIRST` (off).
The gateway gets the patient's own details from their profile (name, each name word of 4+ letters except very common
ones such as Devi or Singh, mobile number, ABHA number; `pipeline.known_details`), used only on this server: the
layout-free fallback blacks out lines holding them, and every final check refuses a masked copy where one is still
readable, with or without a label next to it (reason `patient_details_left`). Checked 2026-12-29: on the 50 AIIMS
photos a made-up profile changes no decision; with a made-up name written on 4 AIIMS and 4 synthetic cards and that
name in the profile, it is blacked out on every AIIMS card and the other formats are not sent.
The same happens when the AI reading fails (no `RX_GEMINI_API_KEY`, an expired key, the AI down): the photo goes to
`not_sent` with `error` = `reading_failed: ...` and the screen says the AI could not read it, so staff can still type
it in (it went to `failed` before, 2026-12-29). Approval needs a medicine name on every home and as-needed line (lines
typed by staff have none until they enter it), so the patient never sees a raw written line.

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

## Reminders and notifications (2026-12-28)

All notifications come from the server through Firebase Cloud Messaging (no alarms on the phone in the pilot). Rules
in `reminders.py` (pure functions, tested with a fixed clock in `tests/unit/test_rx_reminders.py`), database and
clock in `notify.py`, sending in `fcm.py`. Matches the app handover brief (sections 5-7) with the paths above.

- **Clock:** every minute (started with the backend; again on any module request if it stopped) it works out what is
  due for every patient with an approved plan and queues each notification once (`rx_notifications.dedupe_key` is
  unique, so several backend processes never send twice), then sends the queue. A decision by staff wakes it at once.
- **DOSE:** one per time of day with medicines due, at the patient's time (defaults, PROPOSED: morning 08:00,
  afternoon 14:00, night 21:00, any 09:00, India time); up to 3 more, 1 hour apart, until every medicine of that time
  is "taken"; more than an hour late = skipped. Weekly medicines on the same weekday; stop after `until`; as-needed
  and clinic lines get none. **VISIT** 2 days before and on the day, **TEST** 2 days before the test date and on it,
  **VISIT_CHECK** "Did you go?" the 3 days after until answered (a "No" shows on the Patients tab as a missed visit),
  all at the morning time. **RX_STATUS** at once when staff approve (only if it becomes the plan), reject or ask for a
  clearer photo.
- **Message:** notification + data, Android priority high, TTL (dose 1 h, visits 12 h, status 24 h), channel
  (`medicine_reminders`, `visits`, `updates`) and tag (a newer one replaces the older in the tray). `data` holds IDs
  only; title and body are generic (no medicine, diagnosis or name: lock screen), in the phone's language (Hindi unless
  it registered `en`). Texts are DRAFTS in `reminders.TEXTS` and need Dr. Garima's sign-off.
- **Firebase is not set up yet.** Until `RX_FCM_PROJECT_ID` and `RX_FCM_CREDENTIALS` (path to the service-account JSON
  file; falls back to the backend's `FIREBASE_PROJECT_ID` / `GOOGLE_APPLICATION_CREDENTIALS`) are set and the file
  exists, nothing leaves the server: each notification is recorded as `fcm_off` (`no_device` if the patient has no
  phone registered), so the whole flow can be tested. With Firebase set: `sent` / `failed` (error class only); a token
  Firebase reports as gone is removed. Uses its own named Firebase app, so the backend's existing notifications are
  untouched. `RX_REMINDERS=false` stops the clock (APIs keep working).
- **Phones:** `rx_devices` (token, patient, platform, language, app version); one patient per token, so a shared
  family phone moves to whoever registers it last. The token is never written to the audit log.
  A patient signed out everywhere (MPIN changed or reset, account off) loses their phones until the app registers
  again after sign-in; a phone not registered for 60 days is removed by the clock.
- **New plan, same day:** when a new prescription becomes the plan, today's and last night's answers for the same
  medicine (same name and strength) at the same time of day move to the new lines, so a dose already taken is not
  shown as due again (2026-12-29).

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
(synthetic images only, no network or database) and `tests/unit/test_rx_reminders.py` (reminder timing, texts, Firebase
switch).

Patient-facing texts returned by the patient APIs (e.g. "Too many photos today") are drafts that need Dr. Garima's
sign-off (Hindi and English must say the same thing); the app shows its own wording.
