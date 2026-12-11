# API contract review: VDA backend v1 (draft)

**To:** Harish (Flutter app), Akash (AI pipeline)
**From:** Aditya
**Reply by:** _<date>_

## What this is

This is the draft API contract for the FastAPI migration. It describes **today's** NestJS backend exactly as it behaves:
97 endpoints, with every path, request and response. Once you both agree, it is frozen as **v1.0.0**:

- the Flutter app builds against it (you can generate the Dart client from it);
- the new Python backend is tested against it automatically, so it cannot drift.

After the freeze, any change needs both of you to agree.

## Files

| File | Use |
|---|---|
| `openapi.v1.html` | Readable version. Open it in a browser (needs internet for the viewer script) |
| `openapi.v1.json` | The contract itself (OpenAPI 3.1). Also opens at https://editor.swagger.io |
| `COVERAGE.md` | Which status codes were observed for each endpoint, and how many recorded samples back it |

## How it was built

From four sources: the NestJS Swagger export, the route list in the code, the validation rules in the code's request
classes, and **441 real requests recorded against the running backend**, including the 158 reference chat questions.

- Request rules marked *from DTO* are validated by the server. Bodies without a DTO are **not validated today**.
- 11 endpoints are marked `x-vda-review-needed`: their success response is described from the code because the
  recording could not reach it (voice, teleconsultation, report replacement, clinician messages and a few others).
- Chat replies were recorded with the development AI stand-in, not live Gemini. Field names are the same; text differs.

## Harish: please check the endpoints the app uses

Sign-in and profile, sessions, chat turns, prescriptions, reports, voice, push devices, follow-ups, facilities,
schemes, clinical review. For each: do the fields, required/optional rules and error codes match what the app sends
and reads? Is anything the app needs missing?

Things worth knowing for Flutter:

1. **mPIN:** the field is `pin`, exactly 4 digits today. The final mPIN format is still open (see below).
2. **Token refresh:** `POST /auth/refresh` needs `refreshToken` **and** a client-generated `nextRefreshToken`
   (43 characters, `[A-Za-z0-9_-]`). Reusing an old refresh token revokes the whole token family.
3. **Idempotency-Key header** is required on `POST /sessions`, `POST /sessions/{id}/turns` and clinician messages.
   The same key with a different body returns `409 IDEMPOTENCY_CONFLICT`.
4. **Errors** always use one envelope: `{ "error": { "code", "message", "retryable", "patient_safe_message": { "en", "hi", ... } } }`.
   Note that any "not found" comes back as `SESSION_NOT_FOUND`, whatever was missing.
5. **No streaming.** A chat turn is one request and one JSON response.
6. **Uploads** (prescriptions, reports) are multipart, max 10 MB. Reports also need the form field `report_consent=true`.
7. **Text to speech** returns raw audio bytes, not JSON.

## Akash: please check the AI-facing parts

1. `POST /sessions/{id}/turns`: the response (`response_type`, `content` with `summary`, `patient_text`,
   `spoken_summary` and `actions`, the safety status, sources). Are fields missing that only appear in some cases,
   such as emergency replies, prescription questions or approved answers?
2. `GET /admin/knowledge/search`: the default `KNOWLEDGE_MIN_RELEVANCE_SCORE` of 0.70 filters out every result for
   typical queries (best matches score about 0.58). Is that intended, and does the chat RAG path use the same threshold?
3. Evaluation endpoints and escalations: on the live branch nothing creates escalations automatically
   (`createFromSafety` is never called). Intended?

## Open decision for both

**mPIN format:** how many digits, and is it tied to the device? 4 digits means no contract change. 6 digits is a small
contract change. Device binding is new functionality and would be raised as a separate story.

## How to reply

A list of comments per endpoint (method + path) is enough. Mark each as **must change before freeze** or
**note only**.
