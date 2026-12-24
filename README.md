# Sehat Saathi (VDA): prescription photos -> verified medicine reminders (POC)

> **Proof of concept. Do not merge this branch as it is.** It has its own history (no common commit with `dev`).
> The plan (2026-12-24) is to move the prescription part into `dev`'s FastAPI backend (`backend-fastapi/`) as a
> module, on a new branch from `dev`, through a pull request.

What it does: the patient photographs the OPD card; the photo is checked, patient details are hidden on our own
server (privacy gateway, local OCR, nothing sent out), only the masked copy is read by Gemini (two readings),
Dr. Garima's rules turn each line into reminders, and an ANM/MO checks everything on the review screen before the
plan reaches the patient.

The document search and chat POC (knowledge pipeline, admin and patient chat screens, test questions) was removed
from this branch on 2026-12-24; it is in this branch's history up to commit `a1d78eb`.

Nothing here is clinically reviewed. Patient-facing wording needs Dr. Garima's sign-off.

## Run

```bash
cp .env.example .env        # set GEMINI_API_KEY and ADMIN_TOKEN
docker compose up -d --build
open http://localhost:8100/verify   # review screen, password = ADMIN_TOKEN
python tests/test_quick.py          # quick checks (also run in CI)
```

Ports: app 8100, database 5434. `app/main_rx.py` is the app (`app/asgi.py` loads it); the image is `Dockerfile.rx`
(slim: no torch or Docling; about 60 MB of memory idle, about 290 MB while processing a photo; builds for amd64 and
arm64). `/healthz` answers `{"status":"ok"}` when the app and database are up. With `APP_ENV=production` the API
docs are off and the app refuses to start without `ADMIN_TOKEN` (24+ characters), `GEMINI_API_KEY` and a real
database password. Uploads above `MAX_UPLOAD_MB` (15) are refused. `/patient-test` (not in production) is the old
POC patient page, kept only for testing uploads and reminders; its chat tab no longer works.

**Server deployment:** [`deploy/README.md`](deploy/README.md) (Caddy, backups, GitHub Actions). Not needed if the
prescription part goes into `dev`, which deploys to the shared server itself.

## Prescriptions

Flow (one background worker, one prescription at a time; `app/rx/service.py`):

1. **Upload** (`POST /api/rx`): photo quality check (`photo.quality`: short side >= 700 px, brightness 60-252,
   sharpness >= 25). A bad photo is not stored; the app asks for a retake.
2. **Original** saved as `data/rx/<id>/original.jpg` (patient and ANM/MO only; never sent anywhere).
3. **Privacy gateway** (`app/privacy/photo.py`, RapidOCR, offline): finds "Name:" / "Address:" (fallbacks: the
   relative's label row, then the row above "Age/Sex"; Hindi labels with the Devanagari model), blacks out each
   row from where the printed label ends to the right edge, following the tilt and stretched to the row's
   handwriting but not into the next row. Checks after masking: no clinical text under a band, the lines
   nearest the bands still read the same, nothing written in a thin strip above or below a band. Any doubt:
   status `not_sent` (nothing goes to the AI; the ANM/MO types the lines). The report holds only what was done,
   never OCR text. Fields are blacked out only on a recognised layout (`LAYOUTS`: the AIIMS Ballabgarh header); any
   other card is cropped below the "Rx" / "Adv" line and the crop is checked for identity words and mobile numbers.
   An AIIMS card that label masking holds back goes through the layout-free method (`app/privacy/body.py`):
   everything above the lowest identity line is blacked out, then the printed Rx row and identity words further
   down, then the result is read again (method `body_start`, details in `report.fallback`). With it all 50 sample
   cards are sent. It is not used on other layouts: on outside cards it missed names written without a label.
4. **Reading** (`app/rx/read.py`), masked copy only: `RX_READ_MODEL` (default gemini-3.6-flash with
   `RX_READ_THINKING=minimal`, i.e. no thinking, about 4 s a card; since 2026-12-21) falls back to `RX_FALLBACK_MODEL`
   (3.1 Pro, can take minutes), then a cross-check (`RX_CHECK_MODEL` 3.5 Flash-Lite) of the lines
   and a name suggestion for short forms (never applied by itself). Prompts are the ones tested on 50 cards.
5. **Rules** (`app/rx/rules.py`, approved by the programme's clinical lead): schedule per line; any disagreement with the AI,
   or anything missing or odd, flags the line. Follow-ups become visit reminders; a review "with reports" or
   naming tests also gets a test reminder about 5 days before.
6. **Verification** (`/verify`, `/admin/api/rx...`): one photo with the areas hidden from the AI drawn as striped
   boxes (hover or tap shows the original), "Report masking problem", each line's chips open button pickers (how
   often, amount, days, food, reminder type; text boxes only behind "Other…" and "More"), name suggestions for
   low-confidence names (`GET /admin/api/medicines`), lines can be added; condition confirmed with buttons at the top
   (HTN / DM / both / neither / not known). The medicine name as the AI read it can be corrected (the AI's original is kept in
   `rx_lines.ai_name`, with who and when). The list shows photos still being processed (spinner and current step,
   refreshed every 4 s). Verify needs every line ticked, every home medicine with times and days, every TB / "decide" line
   decided and every visit dated. Also: Reject, Ask for a clearer photo. Every change is an `events` row.
7. **Plan**: the newest verified prescription is the patient's active plan (an older one verified later is not
   activated, with a warning). Reminders only from it.
8. **Patient** (`/api/plan`, `/api/reminder-times`, `/api/today`, `/api/dose`, `/api/visit`): chooses clock times
   per time of day; today's reminders with Taken / Not taken / Later (up to 3 more, 1 hour apart; no "off");
   visit reminders 2 days before and on the day, "Did you go?" from the day after; test reminders.

Test: `tools/mask_eval.py` and `tools/body_eval.py gateway` run the gateway over sample cards (originals
read-only, `--network none`). On 50 sample OPD cards (2026-12-21): 50/50 sent (37 by label masking, 13 by the
layout-free fallback), 153/153 medicine lines kept, no name or address handwriting left. On 129 public prescriptions
from other clinics: 20 sent (cropped below "Rx"), none showing patient details; the rest go to the ANM/MO.

### Changes on 22 December 2026

* **Reader:** two readings at once (3.6 Flash with reasoning = the result; without reasoning = the check) with prompt v2
  (`RX_READ_PROMPT=v2`: dose amount and pack quantity kept apart, dose notations taught, worked examples).
* **Confidence per medicine** (`rx_lines.score`, `rx_lines.as_read`): 95 = both readings agree and the name is in the
  official medicine lists, 91 = they agree but the name is not in the lists, 60 = they differ or the name is unclear.
  Calibrated on test prescriptions (each value is at or below the measured share of names read correctly).
* **Medicine lists:** `app/rx/catalogue.py` loads `config/medicine_names_official.txt` (NLEM 2022, Jan Aushadhi,
  NPPA, CDSCO; built by `tools/build_official_names.py`) and `config/medicine_short_forms.txt` (draft, needs clinical
  sign-off).
* **Quick review screen** (`/verify`): only what the card says, a confidence badge, the name editable in place, one
  Approve button (`POST /admin/api/rx/{id}/approve`); the condition is guessed from the diagnosis.
* **Review screen redesign:** the photo fills the screen height; what the AI read sits beside each written line
  (numbered marks on the photo, connectors, exact confidence "High 95%"); queue as a strip at the bottom; key A
  approves and opens the next, arrow keys step, Z zooms; phones show the photo, then the cards. Line positions
  (`box_2d`) come from the CHECK reading (`read.CHECK_PROMPT`) and are copied onto the main reading's lines; stored as
  `rx_lines.as_read.box` / `rx_followups.box` on the original photo. Older readings: `tools/backfill_boxes.py`
  (positions) and `tools/backfill_scores.py` (scores).
* **Privacy checks:** whole OCR lines are checked; the printed doctor label ("Name of the Doctor") is not patient
  identity; a names-list word right after a number ("x 7 dey") is a duration. `app/privacy/names.py` (Indian first
  names and surnames, `config/names/`, BSD-3) is used by the layout-free method. Tested only, not switched on: a local
  vision model that keeps only the medicine lines (`tools/vlm_keep.py`).

## Configuration

| File | What it controls |
|---|---|
| `config/medicine_names_official.txt` | official generic names (NLEM 2022, Jan Aushadhi, NPPA, CDSCO), used by the confidence score and name suggestions |
| `config/medicine_short_forms.txt` | short forms of generic names (draft, needs Dr. Garima's sign-off) |
| `config/names/` | Indian first names and surnames (BSD-3) for the layout-free masking |
| `.env` | `GEMINI_API_KEY`, `ADMIN_TOKEN`, `DATABASE_URL`; optional `RX_READ_MODEL`, `RX_READ_THINKING`, `RX_CHECK_THINKING`, `RX_READ_PROMPT`, `RX_READ_HINDI`, `RX_FALLBACK_MODEL`, `RX_CHECK_MODEL` |

Python changes need `docker compose restart app` (the code is mounted).

## Tools (`tools/`, run by hand, not part of the service)

Evaluation and one-off scripts for masking and reading (`mask_eval.py`, `body_eval.py`, `strip_eval.py`,
`read_eval.py`, `ext_eval.py`, `rx_extract.py`, `backfill_boxes.py`, `backfill_scores.py`, `build_official_names.py`
and others; each file says how to run it). Run them in the app image with the folder mounted and
`--network none` unless the script calls Gemini. Prescription photos and their results contain patient data and are
never committed.
