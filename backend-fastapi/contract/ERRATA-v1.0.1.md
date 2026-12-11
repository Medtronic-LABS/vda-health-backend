# Contract v1.0.0 → v1.0.1: documentation corrections (pending Harish and Akash)

**What changes for clients:** nothing in the API. Same paths, same requests, same responses. Only the contract
document is corrected so it describes what the old backend already returns.

**How these were found:** `tools/check_contract.py` checks every recorded old-backend response (458) against
`contract/openapi.v1.0.0.frozen.json`. After richer test data was added on 2026-12-07 (facilities with city,
coordinates, phone, emergency flag), 35 recorded responses no longer fit the document.

**Why the document was wrong:** response schemas were partly built from the first recordings. A field that was empty
in every first recording was documented as "always null". Error statuses that no first recording triggered were not
listed.

## A. Fields documented as "always null" that can hold a value

`GET /admin/facilities` (each item):

| Field | v1.0.0 says | Old backend returns, e.g. | v1.0.1 |
|---|---|---|---|
| `city` | `null` | `"Faridabad"` | `string \| null` |
| `latitude`, `longitude` | `null` | `"28.4089000"` (decimal as a string) | `string \| null` |
| `emergencyAvailable` | `null` | `true` | `boolean \| null` |
| `pmjayStatus` | `null` | `true` | `boolean \| null` |
| `contactNumber` | `null` | `"9876500001"` | `string \| null` |
| `empanelmentType` | `null` | `"PM-JAY"` | `string \| null` |

`PATCH /dev/demo/patients/{id}` (admin portal): `city` is `null` → `string | null` (returned `"Ballabgarh"`).

## B. Fields documented as "always present" that can be null

`GET /admin/knowledge/documents` (admin portal): `metadata` is `object` → `object | null`; `checksum` is `string` →
`string | null` (both are null for a document registered but not yet processed).

## C. Number type

`GET /telemetry/cost-summary`: `unnecessaryCallsRate` is `integer` → `number` (returned `0.2`).

## D. Error statuses the old backend returns but the document does not list

| Endpoint | Add | Old backend reply (`error.detail.message`) | When |
|---|---|---|---|
| `GET /sessions/{sessionId}/follow-ups` | `403` | `TENANT_ACCESS_DENIED` | the session belongs to another user |
| `POST /sessions/{sessionId}/follow-ups/{followUpId}/attendance` | `409` | `FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED` | attendance already recorded with the opposite answer |
| `POST /admin/facilities/import/documents/{documentId}` | `400` | `state is required; …`, `FACILITY_SOURCE_DOCUMENT_MUST_BE_ACTIVE` | missing state, or document not ACTIVE |
| `POST /admin/facilities/import/documents/{documentId}/file` | `400` | `FACILITY_SOURCE_CHECKSUM_MISMATCH`, `file is required.` | wrong file, or no file |

## Impact on clients
- **Flutter app (Harish):** only D1 and D2 touch patient screens. If the app has a generic error path these already
  work; worth adding a "this session is not yours" (403) and "already recorded" (409) message if not.
- **Admin portal:** A, B, C and D3/D4 affect admin screens only; the portal already displays these values today.
- **Generated client code:** if any client code is generated from the contract, regenerate it after v1.0.1, since
  "always null" fields generate unusable types.

Applied only after both reviewers agree, recorded in `docs/decisions.md`. Re-check at any time:
`uv run --with jsonschema python tools/check_contract.py`.
