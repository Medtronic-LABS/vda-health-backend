# Progress

Reference: `../Backend` @ `bd54f35` (feature/sehat-saathi-clinical-review)

## Phase 0: Inventory and contract freeze

| Step | Status | Notes |
|---|---|---|
| 1. Export and complete OpenAPI contract | **Frozen as v1.0.0 (2026-12-07)** after review by Harish and Akash; see contract/REVIEW-v1.md | `contract/openapi.v1.json` (97 operations) built by `tools/build_contract.py` from the NestJS export (`contract/openapi.nest-export.json`), the route inventory (`contract/routes.inventory.json`) and golden recordings. 95 of 97 operations have recorded evidence; 11 have no successful (2xx) sample yet, listed in `contract/COVERAGE.md` |
| 2. Record golden pairs | **Done, live Gemini (2026-12-07)**: 162/162 chat turns succeed; voice intermittent (Sarvam timeouts) | `golden/`: 20 scenarios, 441 steps, including the 158 replay turns. Real Gemini/Sarvam replies not recorded yet: local keys are placeholders. See `parity/README.md` |
| 3. Schema snapshot | Done | `contract/schema.sql` (29 tables, 36 migrations applied) and `golden/seed.dump` |
| 4. Traceability matrix | Done | `tests/traceability.csv`: 607 test definitions in 57 files |
| 5. Endpoint checklist | Done | Below |

**Gate: passed (2026-12-07).** Contract reviewed by Harish and Akash, corrections applied, approvals recorded in docs/decisions.md, frozen as `contract/openapi.v1.0.0.frozen.json`. All 432 recorded responses conform.

### Open items before the gate

1. Real AI recordings: need valid Gemini and Sarvam keys for the recording instance (check 3).
2. 11 operations without a 2xx sample (`contract/COVERAGE.md`): need fixtures or real AI (e.g. teleconsultation, voice, report replacement).
3. ~~Request schemas inferred from samples~~ Done 2026-12-07: 19 DTO classes merged (enums, lengths, patterns); the 11 unobserved success responses are described from code and flagged `x-vda-review-needed`. Contract validates as OpenAPI 3.1. Review pack: `docs/contract-review-request.md`, `contract/openapi.v1.html`.

### Test baseline of the old backend (2026-12-04)

- **Unit tests** (`npm test`): 46 suites, 631 cases run, 629 passed, 2 failed, plus 1 suite that does not load (known-quirks Q1 to Q3).
- **E2E tests** (`npm run test:e2e`, run against `vda_parity`): **11 suites, all fail to load**. 10 hit the
  `@nestjs/jwt` ES-module error, 1 (`security-attack-vectors`) has a TypeScript error at line 161. No e2e case has a
  passing baseline on the reference commit (known-quirks Q10).
- "967 test cases" in the story came from a rough text search. The real figure is 607 definitions (631 unit cases at run time).

## Phase 1: Foundation (2026-12-07): gate passed

| Item | Status | Where |
|---|---|---|
| Settings with the same env names and NestJS resolution rules | Done | `app/core/config.py` |
| Async database on the existing schema; Alembic empty baseline (not stamped) | Done | `app/core/db.py`, `alembic/` |
| Redis with identical key formats | Done | `app/core/redis.py` |
| Error envelope identical to GlobalExceptionFilter | Done | `app/core/errors.py` |
| class-validator-compatible request validation | Done | `app/core/validation.py` |
| Correlation id, CORS, Express routing quirks, 404 "Cannot METHOD path" | Done | `app/main.py` |
| Patient sign-in (mPIN), profile, refresh rotation, logout, lockout | Done | `app/modules/auth/` |
| Staff dev auth, worker-role guard, rate limiter, idempotency | Done | `app/core/security/` |
| Health, readiness, `/metrics`, Swagger at `/api/v1/docs` | Done | `app/modules/health/`, `app/modules/observability/` |
| Dockerfile, docker-compose, CI workflow | Done (CI not run: no remote) | `Dockerfile`, `.github/workflows/ci.yml` |

**Gate evidence**
- Parity replay (check 2), scenarios health, staff_auth, patient_auth: **37/37 steps identical** (`docs/phase1-parity-report.json`).
- Cross-backend tests (`tests/parity/test_cross_backend.py`): **7/7**: access tokens, PIN hashes, refresh rotation, reuse detection and logout all work across the two backends on one database.
- Tests: 59 unit + integration tests passing, coverage 80% of `app/`; ruff and mypy (strict) clean.
- Jest cases ported: 35 of 607 rows in `tests/traceability.csv` (all specs for the Phase 1 modules).

## Phase 2: Port the features

| Group | Endpoints | Status | Evidence |
|---|---|---|---|
| 1. Sessions, demo patients, follow-ups | 15 | **Done (2026-12-07)** | Parity 50/50 (incl. new dated follow-up scenario); with Phase 1: 87 steps, 79 identical + 8 approved error codes (`docs/phase2-g1-parity-report.json`). Jest rows ported: audit, consent, follow-ups, tenant isolation |
| 2. Facilities, schemes | 10 | **Done (2026-12-07)** | New scenario `facilities_more` (document/file imports, distance, emergency, speciality). All ported so far: 142 steps, 132 identical + 10 approved codes (`docs/phase2-g2-parity-report.json`). 130 tests, 77% coverage |
| 3. Medications, push devices | 7 | **Done (2026-12-07)** | All ported so far: 166 steps, 155 identical + 11 approved codes (`docs/phase2-g3-parity-report.json`). 3/3 push Jest cases ported (medications has no spec). Scenario dates now relative to the run day. 153 tests, 77% coverage. Quirks Q18, Q19 |
| 4. Prescriptions, reports | 19 | **Done (2026-12-08)** | All ported so far: 219 steps, 202 identical + 17 approved (14 codes, 3 OCR confidence 89 vs 87, approved) (known-quirks Q20, `docs/phase2-g4-parity-report.json`). 0 AI cassette misses. 227 tests pass, 2 xfail (OCR). Contract errata v1.0.1 drafted for Harish/Akash (`contract/ERRATA-v1.0.1.md`) |
| 5. Knowledge admin | 11 | **Done (2026-12-08)** | All ported so far: 254 steps, 235 identical + 19 approved (2 new: embedding float tolerance 1e-6, pending confirmation). Embeddings: Python = old code on all 928 chunks (min cosine 0.9999999; onnxruntime 1.26.0 pinned; quirks Q22, Q25). Stored vectors vs old code: Q23. 11/11 knowledge unit cases ported (3 skipped: worker threads / prompt builder → group 6); knowledge-rag e2e (30) → Phase 3 |
| 6. Chat (AI orchestrator) | 1 | **Code + Jest ports done (2026-12-09)** | `POST /sessions/{session_id}/turns` ported: turns service + AI processor (`app/modules/chat/turns.py`, `router.py`, `dto.py`), the full orchestrator (`orchestrator.py`, TS 2193-4429), clinical context stack (`app/modules/clinical/`, 1,516/1,516 vs old code), agents (4,840/4,840) and RAG evaluation (220/220), report Q&A (`reports.service.answer_question`), `escalation.emergency_facilities_for_session`. Earlier pieces identical to the old code: safety gate 305, PII 153, formatter 490, intent classifier 207, approved answers 170, answer judge 528, ASHA 597, prompt builder 576, orchestrator helpers 678 + 4,297 + 960 + 655. **Replay (2026-12-09): 476 steps, 418 identical + 19 approved; all 178 chat steps match, 0 cassette misses; the 39 failures are all group 7 endpoints (not ported yet)** (`docs/phase2-g6-parity-report.json`). Harness fixes in decisions.md (2026-12-09). 158 group 6 Jest cases ported: 157 passing, 1 xfail (turns e2e #14 fails on old code too: retry of a REJECTED turn gives 409 TURN_NOT_REPLAYABLE); suite 10,264 passed. Next: add Harish's scenarios, re-record the golden set from a fresh old-backend process with live Gemini, contract check, ERRATA-v1.0.2 findings |
| 7. Escalations, evaluation, voice, observability, ABDM | 22 | **Code + Jest ports done (2026-12-09)** | Escalations (9 endpoints, `app/modules/escalation/`), evaluation (3, `app/modules/evaluation/router.py`), voice STT/TTS with SraVaani/DhVaani first and Sarvam fallback (`app/modules/voice/`), telemetry traces + cost summary with the ported LangSmith tracer (`app/modules/observability/tracer.py`; its 40 call sites added to the orchestrator and voice), ABDM HIU callbacks (5, `app/modules/abdm/`). **Full replay 2026-12-09: 476 steps, 457 identical + 19 approved, 0 failed, 0 cassette misses** (`docs/phase2-g7-parity-report.json`). Fixes found by the replay: JS array aliasing of knowledge sources (RAG trace), multer "Unexpected field - <field>", correlation id only under the prefix. Quirks Q29-Q31. ABDM gateway client ported 2026-12-10 (`app/modules/clinical/abdm_gateway.py` + `health_records.py`; token cache, X25519/HKDF/AES-GCM, health-information request, push decrypt + notify; differential against the old dist code: 391 decryptPayload cases, 58 HTTP scenarios; quirks Q35). Jest: escalation 2 pass + 1 xfail (Q32, fails on old code too), tracer 14, telemetry 3, voice 8, plus the missed PII spec (31) and scheme-availability (1); 4 abdm-auth-ecdh rows passing since 2026-12-10. Suite: 10,323 passed. Next: Harish scenarios + one re-recording, contract check, ERRATA-v1.0.2 |

Shared pieces added in group 1 and reused later: audit log + background exporter, consent artifacts, session model,
patient-data providers (synthetic, local FHIR files, mobile users). Tests: 104 passing, coverage 79%.

## Phase 3 to 4

**Phase 3 started 2026-12-09** (user decision: Harish scenarios + re-recording postponed until asked).

| # | Check | Status (2026-12-09) |
|---|---|---|
| 1 | Contract | **Pass (option A, 2026-12-09):** 97/97 operations served, none extra; Schemathesis 3 runs (~13,800 requests, staff + patient tokens): every 5xx also happens on the old backend (Q34) after fixing 2 port bugs it found (node-postgres text conversion); oasdiff: current contract = v1.0.1 frozen (no changes) |
| 2 | Responses | Full replay 476 steps: 457 identical + 19 approved, 0 failed (`docs/phase2-g7-parity-report.json`) |
| 3 | AI pipeline | 158/158 replay turns (79 questions x hi/en profile) match on intent, safety, agent/approved answer, final text; every Gemini prompt (which carries the retrieved chunks) matched its cassette |
| 4 | Safety | **18/18 emergency, 2/2 self-harm** (9 + 1 script cases x 2 profiles), all `ESCALATED_BY_RULE`, all identical |
| 5 | Embeddings/RAG | Done in group 5 (928/928 chunks, min cosine 0.9999999; decision 2026-12-08) |
| 6 | Database | Schema after a full run identical to `contract/schema.sql` (0 diff lines); per-table row counts: no table lost rows (seed+fixtures vs after replay) |
| 7 | Clients | Not started (PWA + admin portal against :8000, Playwright) |

**Live AI check (2026-12-10, local; gap 4 of "ready for Harish")**: old and new backend side by side with real Gemini and Sarvam (`PARITY_AI_MODE=live`), same inputs: 13 chat turns (approved answers, schemes incl. a Gemini-written answer, hospitals incl. the Gemini IPHS level choice for ultrasound, emergency, HbA1c, ASHA education), Gemini vision on a synthetic prescription (Metformin 500 mg, Amlodipine 5 mg read by both), Sarvam TTS (audio/mpeg) and STT (Sravaani not running locally, Sarvam fallback, transcript "नमस्ते।" in both). Every structural field matched (status, intent, safety, agent, response type, provenance, sections, cards/facilities, extraction); only Gemini's wording and TTS audio bytes differ, as expected. No key in logs. To repeat on QA once deployed.
| 8 | Tests | **Pass:** all 607 Jest rows mapped (543 passing, 59 xfail confirmed on the old code, 5 skipped with no Python counterpart). ABDM gateway/ECDH ported 2026-12-10 (4 spec rows + 391 crypto cases vs old code + 58 HTTP scenarios; quirks Q35). Suite 10,968 passed, 0 failed. **Coverage 82%** with the in-pytest golden replay |

## Endpoint checklist (97 endpoints, 19 groups)

- [x] **Health/root** (order 1): `GET /`, `GET /health`, `GET /health/liveness`, `GET /health/readiness`
- [x] **Staff auth** (order 1): `POST /dev/auth/admin-login`, `GET /dev/auth/token`
- [x] **Patient auth** (order 1): `POST /auth/signup`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/profile`, `PUT /auth/profile`
- [x] **Sessions** (order 1): `POST /sessions`, `POST /sessions/:session_id/close`
- [x] **Dev demo** (order 1): `POST /dev/demo/session`, `GET/POST /dev/demo/patients`, `GET/PATCH/DELETE /dev/demo/patients/:id`, `POST …/patients/:id/session`, `GET /dev/demo/patient-selection`, `POST …/patient-selection/:id/session`, `GET /dev/demo/sessions/:sessionId/patient-context`, `POST /dev/demo/feedback`
- [x] **Follow-ups** (order 1): `GET /sessions/:sessionId/follow-ups`, `POST …/follow-ups/:followUpId/attendance`
- [x] **Facilities** (order 2): `GET /patient/facilities`, `GET /admin/facilities`, `POST /admin/facilities/import/structured`, `POST …/import/documents/:documentId`, `POST …/import/documents/:documentId/file`
- [x] **Schemes** (order 2): `GET /patient/schemes`, `GET /patient/schemes/:schemeId/eligibility`, `GET/POST /admin/schemes`, `GET /admin/schemes/:schemeId/eligibility`
- [x] **Medications** (order 3): `GET /dev/demo/patients/:patientId/medications`, `POST …/:medicationId/confirm`, `GET …/medications/adherence/events`, `POST …/:medicationId/adherence`, `GET …/:medicationId/adherence/prompt-eligibility/:scheduledDate/:scheduleSlot`
- [x] **Push devices** (order 3): `POST /mobile/push/devices`, `DELETE /mobile/push/devices`
- [x] **Prescriptions** (order 4): `POST/GET /dev/demo/patients/:patientId/prescriptions`, `POST …/prescriptions/:id/approve`, `POST/GET /sessions/:sessionId/prescriptions`, `GET …/prescriptions/current`, `POST /sessions/:session_id/prescription-context`, `GET /admin/prescriptions`, `GET …/:id`, `GET …/:id/source`, `POST …/:id/verify`, `POST …/:id/reject`, `POST …/:id/request-clearer-image`
- [x] **Medical reports** (order 4): `POST/GET /sessions/:sessionId/reports`, `GET …/reports/:id`, `GET …/:id/source`, `POST …/:id/confirm-replacement`, `DELETE …/:id`
- [x] **Knowledge admin** (order 5): `POST/GET /admin/knowledge/documents`, `GET/PATCH/DELETE …/:id`, `POST …/:id/process`, `…/:id/approve`, `…/:id/publish`, `…/:id/supersede`, `POST /admin/knowledge/reindex`, `GET /admin/knowledge/search`
- [ ] **Chat turns** (order 6): `POST /sessions/:session_id/turns`
- [ ] **Escalations** (order 7): `GET /admin/escalations`, `GET …/open-count`, `GET …/:id`, `POST …/:id/messages`, `POST …/:id/end-clinical-chat`, `PATCH …/:id/review`, `PATCH …/:id/response-review`, `GET /sessions/:sessionId/clinical-review`, `POST …/clinical-review/teleconsultation`
- [ ] **Evaluation** (order 7): `GET /admin/evaluation/rag-quality`, `GET …/dashboard-summary`, `POST …/rag-quality/run-controlled`
- [ ] **Voice** (order 7): `POST /voice/stt`, `POST /voice/tts`
- [ ] **Observability** (order 7): `GET /metrics`, `GET /telemetry/traces`, `GET /telemetry/cost-summary`
- [ ] **ABDM callbacks** (order 7): `POST /api/v3/hiu/consent/request/on-init`, `…/consent/request/notify`, `…/consent/on-fetch`, `…/health-information/on-request`, `…/data/notification`
