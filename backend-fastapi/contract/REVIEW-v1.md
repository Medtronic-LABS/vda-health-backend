# API contract v1: review status (frozen as v1.0.0 on 7 Dec 2026)

Reviews: **Flutter app review** (Harish, 7 Dec 2026) and **notes on that review** (Akash, 7 Dec 2026).
Contract: `contract/openapi.v1.json`, rebuilt by `tools/build_contract.py` + `tools/contract_corrections.py`.

**Status values:** Fixed = in the contract · Approved = behaviour change approved 7 Dec 2026 (Aditya, story owner),
in the contract and listed in parity/expected_differences.yaml · Deferred = after v1.0.0 · Noted = no change needed.

## Must change before freeze (Harish 1–12, with Akash's additions)

| # | Item | Resolution | Status |
|---|---|---|---|
| 1 | STT upload part is `audio` | Part renamed to `audio` (binary, required). `provider` left out of v1 (Akash 8): the server chooses. Re-recording a 201 sample waits on Sarvam (see below) | Fixed (sample pending) |
| 2 | `reminder_times` is a list | List of up to 4 strings, each `HH:MM` (from the DTO; our extractor had missed `{ each: true }`) | Fixed |
| 3 | `abhaNumber` missing from sign-in and profile replies | One `UserProfile` schema (optional `abhaNumber`) used by signup, login, refresh, GET and PUT profile | Fixed |
| 4 | `provenance` and `sections[].title` | Added. Provenance enum: KNOWLEDGE, FHIR_R4 (experimental), PRESCRIPTION, REMINDER, PRESCRIPTION_AND_KNOWLEDGE (app-only; backend never sends it, per Akash) | Fixed |
| 5 | Facility fields typed only as null | `FacilityResult` / `PatientFacility` with real nullable types. `iphsLevel` and `emergencyCapability` always present (NOT NULL, default `UNKNOWN`, per Akash) | Fixed |
| 6 | Medication / Investigation item types | Shared schemas, every field nullable, plus `confidence`; used in upload, list and current. `supersedesPrescriptionId` string or null | Fixed |
| 7 | `SESSION_EXPIRED` 410 and `TURN_IN_PROGRESS` | 410 SESSION_EXPIRED and 403 SESSION_CLOSED documented (Akash addition). `TURN_IN_PROGRESS` as its own 409 code changes behaviour: today it is sent as IDEMPOTENCY_CONFLICT, so the app's retry (App.tsx:1156) never fires | Fixed · TURN_IN_PROGRESS Approved |
| 8 | 404s become `SESSION_NOT_FOUND` | Proposed public codes: REPORT_NOT_FOUND, PRESCRIPTION_NOT_FOUND, TURN_NOT_FOUND, plus Akash's MEDICATION_NOT_FOUND, SCHEME_NOT_FOUND, SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE, PATIENT_CONTEXT_NOT_FOUND | Approved |
| 9 | Emergency values as enums | `response_type` (10 values) and `safety_status` (7 values) are enums; prescription `extractionStatus` / `verificationStatus` enums. `intent` kept as an optional free string (Akash 7). The emergency card should rely on `response_type = escalation` alone | Fixed |
| 10 | Sign-up and login marked as needing a token | `security: []` on both | Fixed |
| 11 | Stray `x` field, `file` optional | One required `file` part | Fixed |
| 12 | Required/nullable guessed from samples | Shared schemas carry required lists checked against the code; every other inferred field is optional | Fixed |

## Notes and suggestions

| Ref | Item | Resolution | Status |
|---|---|---|---|
| H note 1 / Akash 6 | A specific code for every error; never derive the code from the HTTP status | Agreed in principle. It is a behaviour change across all endpoints, so it goes with items 7 and 8 into one approval: proposed codes INVALID_CREDENTIALS, ACCOUNT_LOCKED, PHONE_ALREADY_REGISTERED, FILE_TOO_LARGE and the 404 codes above | Approved |
| H note 2 / Akash | `traceparent`, `x-correlation-id`, CORS | Both documented as optional headers on every operation; `correlation_id` explicit in ErrorEnvelope. The FastAPI CORS setting allows all request headers, which includes both | Fixed |
| H note 3 | 503 RATE_LIMITER_UNAVAILABLE in chat recordings | Cause: no AI model was available locally. Re-recorded with live Gemini: all 162 chat turns now succeed | Fixed |
| H note 4 | Push token not validated | v1.1 | Deferred |
| H note 5 / Akash 9 | TTS | Pilot languages hi-IN and en-IN; ta-IN and kn-IN accepted but not supported in the pilot | Fixed |
| H note 7 | File over 10 MB | Documented: today 413 with code INTERNAL_SERVER_ERROR, detail "File too large"; FILE_TOO_LARGE | Fixed · Approved |
| H note 8 | `{sessionId}` vs `{session_id}` | Kept as served; cosmetic | Noted |
| H note 10 | `limit` is a string | Integer 1–50, default 20 | Fixed |
| H note 11 | Untyped follow-up / clinical-review lists | After v1, when the app uses them | Deferred |
| Akash 10 | Patient-safe messages (hi/en) need Dr. Garima's sign-off | Existing messages unchanged. Draft hi/en text for the 12 new codes is in `app/core/errors.py`, marked for her review | Open, not blocking (owner: client) |
| Akash 11 | Unverified extractions shown only as "waiting for verification"; supersede rule | App display rule; supersede rule described on `supersedesPrescriptionId` | Noted |
| Akash 12 | Phone verification | Recorded in the contract: v1 has no phone verification step | Fixed |
| Akash 13 | FHIR_R4 provenance and report calls | Marked experimental, not frozen | Fixed |

## Decision: which shape does v1.0.0 freeze?

**Decided (Aditya, 7 Dec 2026): migration first, then the HLD.** v1.0.0 therefore freezes today's shape
(sessions/turns, voice, prescription context). The HLD v0.4 additions (POST /ask with citations, 15-day history,
server-side reminders and streaks) come later as **new endpoints and optional fields in v1.x**, which do not break
v1.0.0 clients.

## Approvals

| Item | Decision |
|---|---|
| Error codes (items 7, 8, note 1, Akash 6) | Approved 7 Dec 2026 (Aditya). 12 new codes; the new backend sends them |
| Freeze shape | Today's shape; HLD additions in v1.x (Aditya, 7 Dec 2026) |
| Patient-safe wording for new codes | Drafted; Dr. Garima to review (not blocking) |

## Verification after the changes

- The contract validates as OpenAPI 3.1.
- **All 432 recorded responses** (including 162 live-Gemini chat turns) conform to it (`tools/check_contract.py`).
  This check found two more corrections, now applied: emergency replies use a short facility form (no IPHS
  fields, plus `emergencyCapabilityVerified`), and medication `confidence` is a label (HIGH, MEDIUM, LOW, UNKNOWN,
  WORKER_VERIFIED), not a number.
- Frozen copy: `contract/openapi.v1.0.0.frozen.json`.

## Still open (not blocking)

- **Voice samples:** Sarvam calls from the development machine time out intermittently (one TTS success
  recorded). STT has no 201 sample yet; the contract shape is taken from the code (`STTResponse`).
