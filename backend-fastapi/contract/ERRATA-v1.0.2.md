# Contract v1.0.2: running list of corrections (sent; Harish reviewed 2026-12-10, his changes A-C applied)

**Process (Aditya, 2026-12-08):** collect every contract correction found from now on in this one file and send
it as a single batch, instead of several small rounds. Work continues meanwhile as if approved; the frozen contract
file is updated only once the batch is approved.

Found on 2026-12-08 while publishing v1.0.1, by comparing the frozen contract with a rebuild from the newer
recordings. Like v1.0.1 these describe what the old backend already does; no API change. Test-only noise from the
rebuild (e.g. a `favouriteColour` test field, example values) is excluded.

| # | Endpoint | Contract v1.0.1 says | Old backend actually returns | Who is affected |
|---|---|---|---|---|
| 1 | `POST /sessions/{sessionId}/follow-ups/{followUpId}/attendance` (201) | the follow-up **list** shape: `asOfDate, timezone, followUps, progress` | `{"followUpId": "cfu_43cc…", "attendanceStatus": "MISSED", "message": "Please visit the CHC this week."}` | **Flutter app** (patient screen) |
| 2 | `POST /admin/facilities/import/documents/{documentId}` and `…/file` (201) | the structured-import shape: `inserted, updated, associationsCreated, skipped, uniqueSourceCodes` | `{"sourceDocumentId": "4444…", "imported": 3, "state": "Haryana"}` | Admin portal |
| 3 | `GET /admin/facilities` | `specialityCodes`, `supportedServices`: always arrays; `sourceVersion`: always text; `sourceDocumentId`: always null | each can be `null`, and `sourceDocumentId` holds the source document's id after a document import (e.g. `"44444444-…"`) | Admin portal |
| 4 | `POST /voice/stt` (201) | `confidence`, `detectedLanguage`, `fallbackReason` already optional (not in `required`) | **clarification only, no schema change:** `confidence` and `detectedLanguage` are sent only when the speech service returns them, for **every** provider (Sravaani, the default, and Sarvam); `fallbackReason` only when a fallback was used. Read only `transcript` as always present | Flutter app (voice) |
| 5 | `POST /voice/tts` (201) | content type `audio/*` | **no change, keep `audio/*`:** the type is the provider's. Sarvam sends `audio/mpeg`; Dhvaani, the default, sends its server's type (`audio/wav` if none). The recording came from a backend set to Sarvam | none (apps play both) |
| 6 | `POST …/follow-ups/{followUpId}/attendance` | 409 described as `FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED` | `error.code` is **`IDEMPOTENCY_CONFLICT`**; `FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED` is only in `error.detail.message` (not on the public code list). Sending the **same** answer again is not an error (201) | Flutter app (Harish, review of v1.0.1) |
| 7 | `GET /sessions/{sessionId}/follow-ups` and `POST …/attendance` | GET: 403, 404; POST: 400, 409 | both share one session check: add **401**, **403** `TENANT_ACCESS_DENIED`, **404** `SESSION_NOT_FOUND` to both. **404 also covers** a session whose patient record is missing (`PATIENT_CONTEXT_NOT_FOUND` is not public). **A malformed session id (not a UUID) returns 500 `INTERNAL_SERVER_ERROR`, `retryable: true`** on these and every other `/sessions/{sessionId}/…` route: list it (see B3) | Flutter app (Harish) |
| 8 | `GET /sessions/{sessionId}/clinical-review` | `clinicianResponseDeadline`, `firstClinicianResponseAt`, `fallbackShownAt`: always `null` | timestamps while a clinician review is open (the waiting countdown uses them): `string (date-time) \| null` | Flutter app (Harish) |
| 9 | Report responses (`/sessions/{sessionId}/reports…`) | `facts.reportName`, `facts.reportDate`, `replacementOf`: always `null` | text / id when the report prints a name or date, or replaces an earlier report: value `\| null` | Flutter app (Harish) |

Already correct in v1.0.1 (Harish item 4, checked 2026-12-08): chat `content.facility_results[]` (`city`, `address`,
`locality`, `supportedServices`, `emergencyAvailable`) and prescription `supersedesPrescriptionId` are already
`value | null`; `distanceKm` / `travelTimeMinutes` stay as they are (null for patients).

**Evidence still to record (Harish's request):** a chat turn that returns hospitals, a clinical review with a clinician
reply, a report upload with a printed name/date and a replaced report, and a replaced prescription. The clinician-reply case
cannot be produced through the app (see B1); it needs a case created directly in the test database. These scenarios are
added to the golden set and recorded with the group 6 re-recording; `tools/check_contract.py` is re-run then and any
further findings are added here.

Item 1 matters most: an app built from v1.0.1 would expect a list after recording attendance and get a single
confirmation object instead.

## Behaviour notes (no contract change)

These are not corrections to the contract: the endpoints and shapes are right. They describe how the backend
behaves today (old and new backend alike), so the apps are not built around something that never happens.

**B1. An emergency never creates a doctor-review case.** The clinician-review endpoints all work
(`GET /admin/escalations`, `POST /admin/escalations/{id}/messages`, `GET /sessions/{sessionId}/clinical-review`,
`POST …/clinical-review/teleconsultation`), but nothing creates a review case: when a patient reports an emergency,
the app gets the emergency card (call 108/112, nearby hospitals) and no case appears for a doctor. So
`GET /sessions/{sessionId}/clinical-review` answers `reviewRequested: false` after a real emergency, and the
"waiting for a doctor" / doctor-reply screens never show real data. The function that would create the case exists in
the old code but is never called (known-quirks Q5). Making it work is a new feature, outside the migration (Story 2),
and would need its own story. *Who it affects:* Flutter app (Harish) — please don't build flows that rely on a doctor
reply after an emergency yet.

**B2. Opening the clinical-review screen can write.** `GET /sessions/{sessionId}/clinical-review` is not read-only:
once the clinician's response window has passed with no reply, the first such GET sets `teleconsultationOfferedAt` and
writes a `TELECONSULTATION_OFFERED` audit event. The new backend does the same. *Who it affects:* anyone testing or
retrying this call: the second answer can differ from the first.

**B3. A malformed session id gives 500, not 404.** The session id is a UUID column and the routes do not check its
format, so `…/sessions/not-a-uuid/…` returns `500 INTERNAL_SERVER_ERROR` with `retryable: true` (retrying never
helps). Checked on both backends on 2026-12-10 with Harish's six requests: identical status, code and `retryable`.
The new backend keeps this for parity (FastAPI's own 422 is not used: session ids are plain strings in the routes).
Proposed for v1.1: return 404 `SESSION_NOT_FOUND`. The apps never build session ids, so patients are not affected.

**Other notes from Harish's review (2026-12-10), no change in this batch:**
- Item 1: sending the same "missed" answer twice returns the general fallback text in `message`, not that follow-up's
  guidance; `message` is always English.
- Item 6: proposed for v1.1, make `FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED` a public `error.code`.
- Item 9: until a report is verified, `facts` is empty (`reportName: null`, `reportDate: null`, `tests: []`).
