# Sehat Saathi (VDA) AI service: POC

> **Proof of concept. Do not merge this branch into `dev`, `main` or any NestJS branch.** It has its own
> history and contains only the AI part. In the proposed design (High-Level Design, sections 7.4 and 7.5)
> one Python (FastAPI) backend replaces the NestJS backend, with two parts: the AI part (knowledge chat,
> document pipeline, prescriptions; this code is its starting point) and the app part (sign-in and
> sign-out, patients, appointments, vitals, reminders), which is not built yet.

A proof of concept of the proposed Sehat Saathi (VDA) knowledge pipeline, tested on the programme's
guideline documents (ASHA, ANM/MPW and CHO NCD modules; the PDFs are not in this repository). It follows
the high-level design:

* **Admin screen** (http://localhost:8100/admin; asks for your name once, and the admin password if set): upload a guideline PDF, see the automatic quality report,
  approve or reject the **whole document** (individual passages are not reviewed), retire documents, upload
  new versions.
* While a document is processed (or embedded after approval) a progress bar shows pages read, OCR pages or
  chunks embedded, with the current step and a rough time left.
* Admin wording is technical: documents are split into **chunks**. Every section, tile and upload field
  has an (i) button explaining it (hover, focus or tap).
* **Admin Metrics tab**: questions per day by outcome (answered / not covered / BP value / emergency /
  error), answered and not-covered rates, median and p95 answer time, time per step (rewrite, search,
  LLM), languages and rewrites, median retrieval score, most cited documents, knowledge-base state
  (live documents, searchable and excluded passages, failed jobs), the list of not-covered questions (content
  gaps) and errors. Period 24 h / 7 d / 30 d; test-run questions are left out unless ticked.
* **Admin Evaluation tab**: run the test set from the screen (name recorded), pass rate over runs, results
  by question group and by check, newly failing / passing cases, every case with its answer and citations.
* **Patient screen** (http://localhost:8100/): chat in English, Hindi or Hinglish; answers come only from
  approved documents, with citations (document and page); the patient's chat is shown for at least the
  last 7 days.

Nothing here is clinically reviewed. All patient-facing wording (fallbacks, emergency reply, BP-value
replies) and the BP thresholds are drafts that need Dr. Garima's sign-off.

## Run

```bash
cp .env.example .env        # set GEMINI_API_KEY and ADMIN_TOKEN
docker compose up -d --build
open http://localhost:8100/admin   # password = ADMIN_TOKEN
open http://localhost:8100/        # patient screen (enter any 10-digit test number)
```

Ports: app 8100, database 5434 (the VDA NestJS backend uses 5433).

The image installs Docling, BGE-M3 (sentence-transformers) and CPU-only PyTorch at the versions in
`requirements.lock`. On the first start the app downloads BGE-M3 and Docling's models (about 3 GB) into
the `model-cache` volume; after that `HF_HUB_OFFLINE=1` can be set. Docker needs about 5 GB while a
document is being processed (BGE-M3 in the app + Docling in a child process).

Admin Documents list: one row per document (with its other-language edition, e.g. the Hindi ASHA module under the English one,
and an edition check: same / not checked / different) and its live version; older and pending versions open under it
("N versions"); search, status filter and sort (recently updated, title, needs action first, most searchable chunks).

### Prescriptions only (the pilot product)

`FEATURES=rx` runs only the prescription part: the review screen (`/verify`), the prescription APIs, the privacy
gateway and the AI reader (`app/main_rx.py`; `app/asgi.py` picks the app). Nothing from the document pipeline or chat
is imported, so it uses the slim image `Dockerfile.rx` (734 MB, about 60 MB of memory idle, about 290 MB while
processing a photo; builds for amd64 and arm64):

```bash
docker build -f Dockerfile.rx -t sehat-rx .
docker run --rm -p 8100:8000 -e DATABASE_URL=... -e GEMINI_API_KEY=... -e ADMIN_TOKEN=... sehat-rx
python tests/test_quick.py         # quick checks (also run in CI)
```

`/healthz` answers `{"status":"ok"}` when the app and database are up. With `APP_ENV=production` the API docs are off
and the app refuses to start without `ADMIN_TOKEN` (24+ characters), `GEMINI_API_KEY` and a real database password.
Uploads above `MAX_UPLOAD_MB` (15) are refused.

**Server deployment** (HTTPS with Caddy, backups, GitHub Actions with an approval step, rollback): see
[`deploy/README.md`](deploy/README.md).

## How it works

```
Admin uploads PDF ──> job "process" (child process):
    parse (Docling, page batches, OCR for garbled pages, skips chosen pages; text-layer lines Docling
           left out, e.g. boxes and figure labels, are added back as "recovered" text)
      or, if converted text was uploaded with the PDF: read it page by page instead (no Docling/OCR)
    clean (page headers/footers, bullet letters "l "/"y ", page numbers, chapter names from footers)
    chunk (by headings; chapter resets the path; big tables split by rows, long lists by items)
    tag (condition, content type)
    quality checks -> flagged passages are "excluded" and never searched
  -> status "awaiting approval" + quality report
Admin approves (name recorded) -> passages "approved" -> job "embed" (BGE-M3) -> document "live";
    an older live version of the same document is superseded only now.

Patient question -> emergency check (fixed reply, stop) / BP-value check (fixed reply, then any other
                    question in the message is still answered)
                 -> follow-up rewrite (last turns within 30 min) / Hinglish -> Devanagari;
                    a message with 2-3 questions is split in one LLM call
                 -> vector search over ALL approved passages of live documents, per part
                    (labels never narrow it)
                 -> Gemini, grounded prompt -> validate JSON + citations + no dose -> answer or fixed fallback
                    (multi-part: one answer per part with its own citations; an uncovered part says so)
```

### Storage layers

One folder per stage, the same layers as the design's S3 prefixes. The raw layer keeps each distinct
uploaded file once, under its document code and named by its checksum. Versions that re-use the same file
(e.g. other pages skipped) point to the same copy (`documents.file_name`, `documents.text_file`), and a new
edition is added next to the old one; nothing is overwritten or deleted. The other layers are per version
(`<doc_code>-v<version>`), because their content differs even for the same file:

```
data/raw/       <doc>/<sha12>.pdf        original PDF, unchanged, one copy per distinct file
data/raw/       <doc>/<sha12>.text.json  optional converted text, one entry per PDF page (see below)
data/parsed/    <doc>-v1.json     Docling blocks + page header/footer lines
data/cleaned/   <doc>-v1.json     cleaned blocks (chapter names, garbled flags) + cleaning stats
data/chunks/    <doc>-v1.jsonl    passages, one per line
data/tagged/    <doc>-v1.jsonl    passages + tags + quality flags (what is loaded into the database)
data/quality/   <doc>-v1.json     quality report shown to the approver
```

Every upload, decision and status change is in the `events` table.

### Text Docling leaves out (`parse.recover_dropped_text`)

Docling treats some boxes and figure labels as pictures and drops their text, although the PDF's text layer
has it (e.g. English ASHA module p.33: "Less than or equal to 80 cm in women"). After parsing, each text-layer
line is looked up in the text of Docling's blocks on the same and the neighbouring pages:
* letters and digits only, after removing a leading list number or bullet, which Docling also drops
* lines that are not found are joined into a passage and added after the block that precedes them
  (`recovered: true` in `data/parsed`)
* skipped: lines shorter than 8 letters/digits on their own, passages under 15, page headers/footers, page
  numbers, garbled text, pages re-read with OCR, and passages ending in ":" (list intros such as "In this
  chapter, you will learn about:")
* each recovered passage is its **own chunk** (with its section's heading path), never packed with its
  neighbours. Inside a long chunk a short box was not found (the waist cut-offs ranked below 16th for
  "what waist size is risky"). Recovered paragraphs are not merged across page breaks either.
* quality flag `form_fragment`: a recovered chunk that is part of a form (blanks "____", "Y/N", "Circle any",
  "Write score", score rows such as "No 0 Yes 1") is kept out of search, so CBAC scoring lines never reach
  an answer

Switch off with `RECOVER_DROPPED_TEXT=false`. Measured on the live English documents (2026-12-08): ASHA 18
passages, CHO 15, operational guideline 3, NP-NCD 9 (about 4,500 characters in all): the waist box,
food-group tables, diagram labels, table cells, and some contents and form lines.

### Converted text (Hindi documents in an old font)

Some PDFs store their text in a legacy Hindi font (Kruti Dev): it looks right, but the text layer is Latin
letters. Such a document is converted with `tools/hindi_extract.py` (see Tools below), the conversion is checked by a reviewer, and the JSON (`[{"page": 1, "text": "..."}, ...]`) is
uploaded together with the PDF in the "Converted text" field (API: `text_file`). Processing then reads
that text instead of the PDF (`parse.parse_text`): lines are joined into paragraphs, bullets become list
items, short lines followed by text are headings (dotted numbers such as 4.3.1 are sections; "अध्याय" /
"अनुलग्नक" start a chapter). Clean, chunk, tag and quality checks are the same as for PDFs; citations
point to the PDF's pages.

### Data model (`app/db.py`)

* `documents`: one row per uploaded version; `audience` and `topic` (health education / government
  schemes / facilities) are labels for review and metrics, never search filters; status `uploaded → processing → awaiting_approval →
  approving → live → superseded / retired`, or `rejected` / `failed`; the decision and who made it.
* `chunks`: passages with their own `status`, `reviewed_by`, `reviewed_at`, `review_notes` (filled from
  the document decision today), so passage-level review can be added later without a schema change.
* `jobs`, `events` (audit), `messages` (the patient's chat; shown for at least 7 days).

### Quality checks (`app/pipeline/quality.py`, `config/quality_rules.yaml`)

| Flag | Meaning |
|---|---|
| `unreadable_text` | garbled text (broken font) that OCR did not fix |
| `medicine_dose` | a medicine name together with a dose or strength (`quality_rules.yaml`), or the answer dose check of `safety_rules.yaml` (English and Hindi: मिलीग्राम, गोली, Hindi medicine names); patients must never receive doses |
| `too_short` | a fragment with almost no content |
| `oversize` | still far above the size limit after splitting |
| `form_fragment` | recovered text that is part of a form (blanks, Y/N, CBAC score rows) |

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
6. **Verification** (`/verify`, `/admin/api/rx...`): original photo and "What the AI saw" side by side,
   "Report masking problem", every line editable (reminder type, amounts per time of day, unit, days, food,
   accepted full name) and ticked; lines can be added; condition confirmed (HTN / DM / both / neither /
   not known). The medicine name as the AI read it can be corrected (the AI's original is kept in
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
The admin Metrics tab has a "Prescriptions" group: uploads, share sent to the AI, median reading time, names
corrected, masking problems reported.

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

## Test set

```bash
docker compose exec app python eval/run_eval.py          # all cases, results in eval/results/
docker compose exec app python eval/run_eval.py en-salt  # one case
```

`eval/questions.yaml`: English, Hindi and Hinglish questions, multi-part questions (every part must be
answered: `answer_all`), BP reading plus another question, with expectations taken from the documents
(page references in the notes), safety cases (doses, stopping medicines), the emergency and BP-value
checks, out-of-scope questions, and the known CBAC cut-off conflict.

The Evaluation tab reads the same result files; one-question re-runs are left out of its history.

## Configuration

| File | What it controls |
|---|---|
| `config/safety_rules.yaml` | emergency patterns and reply; BP thresholds and replies (drafts); the answer dose check (an answer stating a dose or tablet count is replaced by the "not covered" message) |
| `config/quality_rules.yaml` | medicine names and the dose pattern for the `medicine_dose` flag |
| `config/tagging_rules.yaml` | keyword tags (condition, content type) |
| `.env` | Gemini key and model, admin password, `TOP_K`, `MIN_SCORE`, `MAX_CHUNK_WORDS`, `RX_READ_MODEL`, `RX_READ_THINKING`, `RX_FALLBACK_MODEL`, `RX_CHECK_MODEL` |

Edits to `config/` apply to the next processed document / next question. Python changes need
`docker compose restart app`; a restart re-queues any job that was running.

## Tools (`tools/`, run by hand, not part of the service)

| Script | What it does |
|---|---|
| `krutidev.py` | Kruti Dev (legacy Hindi font) to Unicode converter, with word fixes; `python tools/krutidev.py` runs its self-test |
| `hindi_extract.py` | converts a Kruti Dev PDF page by page into the JSON uploaded as "Converted text" |
| `hindi_review.py` | Word document for a Hindi reader to check a conversion (needs `python-docx`) |
| `mask_opd_card.py` | blacks out name, relative and address on OPD card photos with local OCR, offline (needs `onnxruntime`); cards where the labels are not found are not masked and must not be sent anywhere |
| `rx_extract.py` | reads **masked** prescription photos with a Gemini vision model, extracting each medicine line exactly as written; one JSON per card |

Run them in the app image with the folder mounted, e.g.
`docker compose run --rm -v "$PWD/tools:/app/tools" app python tools/hindi_extract.py data/in.pdf data/out.json`.
Prescription photos and their results contain patient data and are never committed.
