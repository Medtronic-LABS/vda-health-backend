# Known quirks

Old behaviour that looks wrong but is ported as-is (docs/migration-guide.md rule 3). Each entry: what, where, why it looks wrong, decision.

## Q1. Escalation review test fails on the reference commit
- **Where:** `../Backend/src/escalation/escalation.service.spec.ts:44`, "records a review outcome and its operational audit event"
- **What:** expects status `TRUE_POSITIVE` after a review, but the service leaves it `OPEN`.
- **Why it matters:** either the test or the service is out of date. The port follows the **service** behaviour (the running system). Ask Akash/Manoj which is intended before porting the escalation module.

## Q2. OCR multi-column report test fails on the reference commit
- **Where:** `../Backend/src/reports/report-ocr.service.spec.ts`, "keeps clear CBC rows and marks an uncertain platelet row partial in a multi-column PNG"
- **What:** OCR returns extra rows compared with the expected result (tesseract.js output differs).
- **Why it matters:** OCR output also depends on the engine version. Python `pytesseract` will differ again, so report parity needs tolerance rules agreed before the reports module.

## Q3. ABDM provider-selection test suite does not load
- **Where:** `../Backend/src/abdm/abdm-provider-selection.spec.ts`
- **What:** "Must use import to load ES Module: @nestjs/jwt". The suite never runs, so its cases are unverified.
- **Why it matters:** these cases have no passing baseline. Port them from the test intent and the service code, and mark them in `tests/traceability.csv`.

## Q4. Out-of-scope questions without Gemini return `RATE_LIMITER_UNAVAILABLE`
- **Where:** chat turn pipeline (found in earlier local replay runs)
- **What:** the error code names the rate limiter, but the real cause is the missing Gemini key.
- **Decision:** port as is.

## Q5. `createFromSafety` is never called
- **Where:** escalation service on the live branch
- **What:** safety events no longer create clinical escalations automatically.
- **Decision:** port as is; flag to the team.

## Q6. Knowledge search returns nothing at the default relevance threshold
- **Where:** `GET /admin/knowledge/search`, `KNOWLEDGE_MIN_RELEVANCE_SCORE=0.70`
- **What:** with the local MiniLM embeddings, the best matches for typical queries score about 0.55 to 0.60, so the default threshold filters out everything. With `minRelevanceScore=0.1` the same queries return 4 to 5 chunks.
- **Decision:** port as is. Parity check 5 uses explicit low thresholds (`search-low-threshold-*` steps) so retrieval can actually be compared. Flag to Akash: the chat RAG path may use the same threshold.

## Q7. ABDM callback paths carry the global prefix twice
- **Where:** `src/abdm/controllers/abdm-hiu-callback.controller.ts`
- **What:** the controller path is `api/v3/hiu/...` and the global prefix `/api/v1` is added, so the live paths are `/api/v1/api/v3/hiu/...`. The ABDM gateway would normally call `/api/v3/hiu/...`.
- **Decision:** the contract records the real served paths (`/api/v1/api/v3/...`). Flag to the team.

## Q8. Unknown resources return `SESSION_NOT_FOUND`
- **Where:** global exception filter. Any `NotFoundException` (unknown patient, document, scheme, report, prescription) is reported as `code: SESSION_NOT_FOUND`.
- **Decision:** port as is. The real reason only appears in server logs (`message=REPORT_NOT_FOUND`, etc.).

## Q9. Inline-typed bodies are not validated
- **Where:** endpoints whose body is an inline TypeScript type instead of a DTO class (for example `POST …/medications/:id/adherence`, `POST /dev/demo/feedback`).
- **What:** invalid values pass through: an adherence `status` of `SOMETIMES` is stored, and a feedback body without `helpful` causes a 500.
- **Decision:** port as is. The Pydantic models for these routes must stay permissive to match.

## Q10. None of the e2e suites run on the reference commit
- **Where:** `../Backend/test/*.e2e-spec.ts` (11 suites)
- **What:** 10 suites fail to load with "Must use import to load ES Module: @nestjs/jwt"; `security-attack-vectors.e2e-spec.ts` fails to compile (line 161).
- **Why it matters:** the story asks for 100% of existing tests ported and passing, but these have no passing baseline. Port them from their intent and the code, mark them in `tests/traceability.csv` as `no_baseline`, and tell Manoj.

## Q11. Rate-limit keys use the Express form of the client IP
- **Where:** `tenant-rate-limiter.guard.ts` keys mobile sign-in limits by `req.ip`, which Express reports as `::ffff:127.0.0.1` for IPv4 clients on a dual-stack listener.
- **Decision:** the Python guard formats IPv4 addresses the same way so both backends count against the same Redis bucket during QA. Behind a proxy the old app does not trust `X-Forwarded-For`, so all patients behind one proxy share a bucket. Ported as is; flag before go-live.

## Q12. Paths are case-insensitive and ignore a trailing slash
- **Where:** Express defaults (`strict` and `caseSensitive` routing off).
- **Decision:** reproduced in `app/main.py` by rewriting the fixed path segments to the registered spelling; parameter values keep their case.

## Q13. `.env.example` ships invalid Sarvam model names
- **Where:** `../Backend/.env.example` sets `SARVAM_SAARAS_STT_MODEL=sarvam-saaras-stt-v1` and `SARVAM_BULBUL_TTS_MODEL=sarvam-bulbul-tts-v1`; Sarvam rejects both (valid: `saaras:v3`, `bulbul:v3`, the code defaults). Also `GEMINI_API_KEY_1=your_key_here` silently shadows a real `GEMINI_API_KEY`, because numbered keys take priority.
- **Decision:** behaviour ported as is; our `.env.example` leaves these empty so the code defaults apply. Tell the team: environments built from the old example have broken voice and AI.

## Q14. The demo capability dataset is empty
- **Where:** `../Backend/src/data/facility-capabilities/haryana.json` is a 0-byte file; the loader logs a parse warning and returns no capabilities.
- **Decision:** copied as is (`app/data/facility-capabilities/haryana.json`); chat service searches therefore never attach demo capabilities today.

## Q15. `timestamp without time zone` columns are read as server-local time
- **Where:** knowledge documents/chunks (`createdAt`, `updatedAt`, `effectiveDate`, `reviewDate`). TypeORM interprets them in the Node process's time zone (IST on the dev machines, UTC in containers), so API timestamps shift with the server's TZ.
- **Decision:** `js_iso()` does the same (naive values use the process's local zone). Run both backends with the same `TZ` in QA.

## Q16. Admin facility search ignores distance
- **Where:** `GET /admin/facilities` returns `search()` results in database order (government first, then name); `latitude`/`longitude` only widen the candidate pool. Distance and emergency ranking apply only to `searchWithSchemes` (patient and chat paths).
- **Decision:** port as is.

## Q17. Undefined filters are dropped from TypeORM lookups
- **Where:** `POST /admin/schemes` without `sourceDocumentId` looks up "any document of the tenant" (TypeORM ignores undefined where-keys), then fails on the NOT NULL insert (500).
- **Decision:** reproduced (`app/modules/schemes/service.py`).

## Q18. Adherence body is not validated
- **Where:** `POST /dev/demo/patients/:patientId/medications/:medicationId/adherence` types its body as a plain object literal, so the global ValidationPipe checks nothing. Any `status` string is stored (the golden run stores `"SOMETIMES"`); a missing or malformed `scheduledDate` reaches Postgres and fails as a 500. The response echoes the request values, not the stored ones.
- **Also:** the confirm and prompt-eligibility routes never check that the medication belongs to `:patientId` (only list, events and record resolve the patient).
- **Decision:** port as is (`app/modules/medications/`). Dates are bound as text and cast by Postgres, as TypeORM does.

## Q19. Push device routes accept anything while FCM is unconfigured
- **Where:** `PushNotificationsService.register/unregisterAll` return before validating when Firebase is not initialised, so `POST /mobile/push/devices` answers `{"registered": true}` even with no token (golden step `register-missing-token`). Token validation (`INVALID_PUSH_TOKEN`) only runs when `FIREBASE_PROJECT_ID` and `GOOGLE_APPLICATION_CREDENTIALS` point at a real credential file.
- **SDK note:** the Node SDK reports a dead token as `messaging/registration-token-not-registered` or `messaging/invalid-registration-token`; the Python SDK raises `UnregisteredError` for the first. Both are treated as "delete the device" (`_token_gone`). Check with a real FCM project in QA.
- **Decision:** port as is (`app/modules/notifications/service.py`).

## Q20. Report OCR is not byte-identical to tesseract.js (engine difference, not a logic change)
- **Where:** `app/modules/reports/ocr.py` vs `src/reports/report-ocr.service.ts`. The old engine is tesseract.js 7 (Tesseract 5.1.0-288 compiled to WASM), sharp and pdf.js; the port uses Tesseract 5.5.1, Pillow and pypdfium2 with the same model files.
- **Measured (15 fixtures, 2026-12-08):** 9 identical. Same text, different confidence or boxes: `conflict-photo.png` (95 vs 96), `hba1c-photo.png` (87 vs 89), `scanned-glucose.pdf` (boxes, pdfium vs pdf.js rendering). Different text: `table-glucose.png` ("6.2%" vs "6.2 %"; same value), `text.pdf` (OCR not used: the text layer, which matches exactly, wins), `small-text-glucose.png` (the faint HbA1c row is not recovered by the second-pass "rescue", so the reading is POSSIBLY_PARTIAL and HbA1c is missing).
- **Parity:** 3 golden steps differ only in `facts.tests[0].source.confidence` (89 vs 87) for `hba1c-photo.png`.
- **Decision:** pending. Needs Aditya's approval as an expected difference (and Dr. Garima's view on the small-text case), or further work on the rescue preprocessing.

## Q21. Prescription dates use JavaScript's Date parser
- **Where:** `parseDate()` in `prescription.service.ts` feeds Gemini's `prescriptionDate` to `new Date()`: "2026-09-14" is UTC midnight, "14/09/2026" is Invalid Date (month 14) and becomes null, "09/14/2026" is accepted as local time. Stored in a `timestamp without time zone` column as server-local wall time.
- **Decision:** ported (`js_parse_date` in `app/core/jsjson.py`): ISO forms exactly, plus M/D/YYYY and "Mon D, YYYY" / "D Mon YYYY". Other legacy forms V8 accepts become null.

## Q22. Long texts lose their [SEP] token before embedding
- **Where:** transformers.js 2.17 (`LocalSemanticEmbeddingProvider`): the tokenizer adds [CLS]/[SEP] and then truncates to 512 ids, so a text over 512 tokens is embedded as [CLS] + 511 word pieces with no [SEP]. The HF `tokenizers` library would keep [SEP]. 4 of the 928 stored chunks are that long.
- **Decision:** reproduced (`app/integrations/embeddings.py`), otherwise those 4 vectors differ (cosine 0.9965).

## Q23. 133 stored chunk vectors are not reproducible on this machine, even by the old code
- **Where:** `knowledge_embeddings` (all 928 created 2026-09-24). Re-embedding with the old backend's own code here gives cosine 0.9958-0.999 for 133 chunks (int8 kernels differ by CPU / onnxruntime build); the other 795 match.
- **Impact:** none on the migration: the new backend reproduces the old code exactly (all 928, min cosine 0.9999999), so queries embed identically and retrieval over the same stored vectors is identical. Check 5's "re-embed vs stored >= 0.999" bar cannot be met by either backend on this machine.

## Q24. Knowledge admin responses echo TypeORM's in-memory objects
- **Create:** `POST /admin/knowledge/documents` returns the object saved *before* auto-processing runs, so it says `"status": "UPLOADED"` (and no chunks) although the stored row is already REVIEW_REQUIRED. It also returns `metadata.rawContent`, the full document text.
- **Update:** `PATCH /admin/knowledge/documents/{id}` does `Object.assign(entity, body)`: every request key is echoed in the response, unknown keys included (`{"x": 1}` comes back), while only entity columns are stored. `tenantId` is not in the immutable list, so a body can move a document to another tenant.
- **Reindex** only re-processes PUBLISHED or APPROVED documents; ACTIVE (what publish sets) is skipped, so reindex returns 0 for published documents.
- **Upload size:** the knowledge upload has no multer size limit (unlike prescriptions and reports).
- **Decision:** all ported as is (`app/modules/knowledge/admin.py`).

## Q25. transformers.js keeps Devanagari vowel signs when it "strips accents"
- **Where:** transformers.js 2.17 BertNormalizer: lower-case, NFD, then removes only U+0300-U+036F. The Rust `tokenizers` BertNormalizer removes every combining mark (Mn), which deletes Devanagari matras and the virama, so Hindi text tokenizes differently. Also the text stays NFD (nukta letters decomposed).
- **Decision:** reproduced with a custom normalizer sequence in `app/integrations/embeddings.py`. Checked on Hindi, nukta, accented Latin and English queries: identical tokens, cosine 1.0. Found by the group 5 search port (golden step knowledge/29, a Hindi query).

## Q26. Clinical context (ABDM stack) odd behaviour, ported as is
Found while porting `src/abdm/` (group 6, `app/modules/clinical/`). All reproduced; none fixed.
- **One record per FHIR bundle:** `fhir-normalizer.service.ts` gives every record in a bundle the same `sourceRef`, and `clinical-context.service.ts` `deduplicateRecords` dedupes by `sourceRef`, so a multi-entry bundle reaches the AI as only its first non-stale record. `processPushedDataNotification` always normalizes as MEDICATION.
- **The FHIR normalizer invents values:** missing fields become lab value "Normal", interpretation "normal", severity "moderate", "Take with water", "Daily", "As directed", "Standard Range". A missing date becomes "now", so it is never stale. A Bundle with `entry: []` plus any other key is treated as one resource.
- **Profile dates invert** (`development-health-record.service.ts` `getPatientRecords`): JSON string dates are not `instanceof Date`, so a dated record normalizes to `null` and an undated one gets "now". Every profile record is stamped `date: now`, so staleness never applies to synthetic or file patients.
- **Profile status ignored:** medications, diagnoses and allergies are always `'active'` with `endDate: null`.
- **Interpretation without provenance:** development fixture labs carry `interpretation: "abnormal"` but no `interpretationProvenance`, so the AI sees "abnormal" with provenance "UNAVAILABLE".
- **Non-UUID session id:** the dev health-record service looks the session up first; Postgres rejects a non-UUID and it surfaces as 503 `HEALTH_RECORD_UNAVAILABLE`. The dev-subject/tenant gate is skipped whenever a patient resolves; file patients ignore the tenant.
- **Unknown record category:** gives `new Date(NaN)` as the staleness threshold and, if first, filters out every fixture record. `MAPPING[intent] ?? []` reads Object.prototype members (`toString` → empty context, `constructor` → TypeError). Not reachable from the classifier.
- **Prescriptions never reach the prompt:** `ai-orchestrator.service.ts` ~3805 rebuilds the context for `buildMinimizedContext` without `prescriptions`.
- **ABDM success looks like "no records":** a configured ABDM returns empty bundles with no unavailable categories (data arrives later by push).
- **Ported since (2026-12-10, see Q35):** the ABDM gateway client (`AbdmGatewayAuthService`, `AbdmEcdhService`, the health-information request, push processing, transfer-status notify) in `app/modules/clinical/abdm_gateway.py` and `health_records.py`; the 4 `abdm-auth-ecdh.spec.ts` rows pass. Still not ported: V8's non-ISO date strings ("2026/08/01") are not parsed.

## Q27. Agents and RAG evaluation odd behaviour, ported as is
Found while porting `src/agents/` and `src/evaluation/` (group 6, `app/modules/agents/`, `app/modules/evaluation/`).
- **Stale Jest case:** `test/knowledge-rag.e2e-spec.ts` #16 expects `general-health-agent` → `preventive_health`, but `agent-knowledge-mapper.ts` maps it to `clinical_guidelines`. It fails on the old code too; ported as xfail(strict).
- **Mapper reads Object.prototype:** `MAPPINGS[key]` with `constructor`/`toString`/`__proto__` finds a built-in, so `getTargetDomain` returns undefined (skipping the intent fallbacks) and `isDomainPermitted` throws. Agent ids never come from users.
- **Prototype texts:** the general-health and greeting agents answer "Conversation processing is available in the prototype." Facility/referral default to Hindi without a language; scheme and teleconsultation throw if `intentMetadata.language` is not a string; medication throws without `intentMetadata`.
- **Medication agent ignores dosage:** both `dosage` and `frequency` come from `instructions` (fallbacks `''` and `'As prescribed'`). **Lab agent** prints "undefined: …" for a missing `testName` and shows a value of 0 as blank.
- **runControlled scores are partly invented:** with no or a failing judge and no match, faithfulness is a hardcoded 0.90/1.0 and answerRelevancy 0.92/0.86; the judged text is a synthetic "title: content" string. Escalation traces store precision, recall and faithfulness as 1.0. "Successful/failed" uses `>= 0.8` in runControlled but `=== 1.0` in the dashboard.
- **Dashboard:** escalation recall counts any `emergency` trace with answerRelevancy >= 0.9; `stateIsolationRate` is always null; `totalCases` is the constant 25.
- **adminSummary:** the per-status counts are not filtered by tenant (the others are).
- **Truncation splits emoji:** `slice(0, N)` can cut a surrogate pair; a text column stores U+FFFD, and in jsonb chunk content Postgres rejects the insert. Both reproduced.

## Q28. A failed turn cannot be retried with the same Idempotency-Key
- **Where:** `src/conversations/turns.service.ts:405-415`. A turn that failed in processing is stored as REJECTED; a retry with the same key finds it and returns 409 `TURN_NOT_REPLAYABLE`. The old spec `test/turns.e2e-spec.ts` case 14 expects 201 and fails on the old code too (that spec also fails 10 of 19 cases on the reference commit because of its own mocks).
- **Decision:** ported as is; the case is xfail(strict) in `tests/integration/test_group6_specs_turns.py`.

## Q29. TypeORM 1.x throws on null/undefined `where` values (escalations without a sessionId)
- **Where:** TypeORM 1.1 (`invalidWhereValuesBehavior` defaults to "throw"); `src/escalation/escalation.service.ts` `sendClinicianMessage` and `reviewResponse` (CORRECTED) query `{ id: turnId, sessionId: escalation.sessionId }`.
- **What:** an escalation stored without `sessionId` (the column is nullable in the database although the entity says otherwise) makes both actions fail with 500 before anything is saved. Since `createFromSafety` is never called (Q5), only directly inserted escalations exist, like the parity fixture.
- **Decision:** ported as is (`_where()` in `app/modules/escalation/service.py` raises the same way).

## Q30. Escalation patient fallback stamps a second timestamp
- **Where:** `patientFallbackState`. After marking `teleconsultationOfferedAt` in the database, the old code sets the in-memory value to a new `new Date()`, so the response's `fallbackShownAt` is a few ms later than the stored value. Ported as is.

## Q31. Telemetry and voice
- `/telemetry/traces` and `/telemetry/cost-summary` have no guard (docs/migration-guide.md §9 hardening pending). They serve an in-memory ring buffer of the last 100 traced turns, so each backend instance has its own and a restart empties it.
- Prescription-context turns and `prescription_context_required` turns are never traced; approved answers, education answers, adherence answers and authority deflections are traced but never ended, so they never reach the buffer.
- The ABDM data-push callback (`POST /api/v1/api/v3/hiu/...`, note the doubled prefix) goes through the ported `AbdmHealthRecordService.process_pushed_data_notification` (Q35).
- Paths outside `/api/v1` (except `/metrics`) get no correlation id: Nest registers `forRoutes('*')` middleware under the global prefix, so their 404 body says `"correlation_id": "unknown"` and there is no `x-correlation-id` header.

## Q32. Escalation review never changes the case status (stale Jest case)
- **Where:** `src/escalation/escalation.service.ts` `review()` records the outcome but leaves `status` OPEN (the chat lifecycle is separate); `escalation.service.spec.ts` "records a review outcome…" still expects `TRUE_POSITIVE` and fails on the old code (64/65 in the old run). Ported as is; the case is xfail(strict).
- **Also:** `createFromSafety` is ported (`escalation.service.create_from_safety`) and tested, though nothing calls it (Q5).

## Q33. Old e2e specs are stale against the reference commit (batch 1)
- Run read-only on the old code with an inline ts-jest config (diagnostics off), the old e2e suites do load: app 1/1, session-consent 14/15, security-attack-vectors 46/46, pii-safety 10/37 (19 of those failures are 503s from the dev AI provider).
- Stale expectations, failing on the old code too (xfail in Python): session-consent #11 locks the wrong Redis key (the interceptor locks the sha256 scope hash) and expects 504 UPSTREAM_TIMEOUT where a held lock gives 409 TURN_IN_PROGRESS; pii-safety #16-18, #27-28 expect older emergency wording ("108 या 112 पर फ़ोन करें"), #19-21 older self-harm wording. Python returns exactly the old code's current texts.
- **Batch 2 (ai-orchestration, patient-conversation, knowledge-rag).** These suites run AppModule with the old `.env` (`AI_PROVIDER_ENABLED=false`), so the development AI provider answers; its reply fails the patient-response contract and many turns end in 503 PATIENT_RESPONSE_UNAVAILABLE on the old code too. Two suites' own harnesses are broken as shipped (ai-orchestration: mock DataSource has no `getRepository()` → every turn 500; knowledge-rag: mock turn lookup always PROCESSING → 409); with the mocks completed in a scratch copy, the old code gives 13/34, 13/30 and 27/30, exactly the Python pass/xfail sets. Other stale expectations: per-intent agents where the old code answers via `authority-boundary`/`clinical-record-facts`, no `ai_context_requested` audit, English stop-medicine reply, missing `content.hi`/`medications`/`lab_results`.

## Q34. 5xx responses on odd input that the new backend keeps (Schemathesis, 2026-12-09)
Three Schemathesis runs (~13,800 generated requests) found 39 + 36 + 33 server errors; after the node-postgres fix every one behaves identically on the old backend (same status from the same database state). Main causes, all old behaviour:
- **Ids that are not UUIDs** in a path (`/admin/escalations/0`, `/sessions/0/...`, `/admin/prescriptions/0`, knowledge documents, follow-ups, patient context, medications): Postgres rejects the uuid cast → 500.
- **NUL characters** (`\u0000`) in query strings or text (admin facilities/schemes search): Postgres rejects them in text → 500.
- **Untyped bodies** (dev demo feedback/patients, admin schemes, facilities import, ABDM data push with non-object entries) reaching code that assumes a shape → 500.
- `POST /voice/tts` with empty text → 503 "Voice service is currently unavailable." by design.
- Not compared: JSON key order of the synthetic-patient create response (it follows the input order in the old backend; clients do not depend on key order).

## Q35. ABDM gateway client (HIU data flow) odd behaviour, ported as is
Found while porting `src/abdm/services/abdm-gateway-auth.service.ts`, `abdm-ecdh.service.ts` and the gateway half of
`abdm-health-record.service.ts` (2026-12-10). All reproduced and differential-tested against the old dist code
(`tests/unit/test_group7_specs_abdm_ecdh.py`, `tests/unit/test_group7_abdm_gateway_http.py`); none fixed. None of it is
reachable today: ABDM is off and there are no gateway credentials.
- **The transaction id is our own REQUEST-ID.** `fetchRecords` stores the transaction under the REQUEST-ID of the
  health-information request; the id the HIE-CM assigns arrives in the `health-information/on-request` callback, which
  is only logged. A real HIP push carries the HIE-CM id, so it never matches a stored transaction, is base64-decoded
  without decryption, normalised, and dropped.
- **The data push URL is a 404.** `dataPushUrl` is `ABDM_CALLBACK_URL` + `/api/v3/hiu/data/notification`, but the app
  serves the callback under the global prefix (`/api/v1/api/v3/hiu/data/notification`, Q31).
- **Crypto scheme is not the ABDM (Fidelius) one as far as the code shows:** salt = hiuNonce ‖ senderNonce, empty
  HKDF info, IV = first 12 bytes of the payload, tag = last 16. Not verified against a real HIP.
- **Decryption failures are silent.** Any error (bad key, bad tag, wrong nonce) falls back to base64-decoding the
  ciphertext, so the "decrypted" text is binary garbage that the FHIR normalizer stores as a `rawText` record. A
  payload of 28 bytes or less is never decrypted. Node's DER parser ignores trailing bytes after a key (the port cuts
  the input to its first DER element to match).
- **Pushed data goes nowhere.** Every entry is normalised as MEDICATION; `completed` is set after the first page
  whatever `pageCount` says; the stored bundles are never read (`fetchRecords` returns empty bundles and nothing calls
  `getTransactionState`); transactions are never evicted (memory grows per request) and the key pair `expiry` is not
  enforced. The map lives in one process, so with several workers/instances a push only matches on the instance that
  made the request.
- **Transfer-status notify is hardcoded:** `hipId: 'ABDM_HIP'`, one status response for `CC-001` with `hiStatus: 'OK'`
  and `sessionStatus: 'TRANSFERRED'`, even when decryption failed or the transaction is unknown (then `consentId: ''`).
  The notify `fetch` has no timeout and its status is ignored; the callback awaits it, so a slow gateway holds the
  HIP's push request open.
- **Raw error messages become provider error codes.** `providerErrorCodes` carries the last error message, e.g.
  `fetch failed`, `This operation was aborted`, `Invalid time value`, a V8 JSON parse error, or
  `ABDM Gateway Auth failed status=401: <gateway response body>` (the gateway body is copied verbatim).
- **Timers:** the per-attempt abort timer starts before the token request, so a slow token request eats the data
  request's budget (the token request has its own timer of the same length). The token body is read after the
  timer is cleared, so a slow token body is never aborted; a slow data-request body is.
- **Token cache:** a non-numeric `expiresIn` ("soon") gives a NaN expiry and the token is never reused; a numeric
  string ("120") works. A 401 from the data request does not clear the cached token, so the retry reuses it.
  `fetch` follows redirects (a 302 turns the POST into a GET without body).
- **Port limitations (not old behaviour):** V8's JSON.parse messages are reproduced for three shapes only (end of input,
  extra data, unexpected token with V8's context snippet); V8's more specific messages ("Expected ',' or ']' after
  array element", "Unterminated string", ...) are not. Finite-field DH keys (which Node's `diffieHellman` also accepts)
  are not handled; the HIU key is always our own X25519 key. An array-like push `content` with a `length` of 2^31 or
  more fails as an allocation error instead of trying to allocate it.
