# Migration guide — VDA Backend (FastAPI)

This repo is the Python/FastAPI rebuild of the VDA (Sehat Saathi) backend. It is **Story 2**: rebuild the existing
NestJS backend with the **same API contract**, on the **same PostgreSQL + pgvector database**, and prove it behaves
the same before traffic is switched by changing only the base URL.

The full plan is in `../ref_docs/Story 2 - VDA Backend Migration to FastAPI - Execution Plan.docx`. This file is the
working version of that plan. If the two disagree, stop and ask.

---

## 1. Non-negotiable rules

1. **Same contract.** Every path, HTTP method, query param, request body, response body, status code, header and
   error shape must match the old backend. The source of truth is `contract/openapi.v1.json` once Phase 0 freezes it.
2. **No schema changes.** Never create, alter or drop tables, columns, indexes or enums. Alembic is stamped at the
   existing schema and stays empty. If something looks like it needs a schema change, stop and ask.
3. **No logic changes.** Port behaviour as it is, including odd behaviour. Record anything that looks wrong in
   `docs/known-quirks.md` (what, where in the old code, why it looks wrong). Don't fix it. The only allowed
   differences are the ones listed in `parity/expected_differences.yaml` (see §9).
4. **No new features.** No OTP, no streaming, no new endpoints, no redesign. (The story text mentions "auth/OTP"
   and "streaming"; neither exists in the old backend. Ignore them.)
5. **Same models, same keys.** Gemini `gemini-3.5-flash`; Sarvam `saaras:v3` (STT), `bulbul:v3` (TTS), translation
   and language detection; self-hosted Sravaani/Dhvaani first with Sarvam as fallback; local embeddings
   `all-MiniLM-L6-v2` (quantized, 384 dims). Same `.env` variable names, same keys. Don't swap providers or models.
6. **The old repo is read-only.** Read `../Backend` freely, but never edit, commit to, or run migrations from it.
   The scripts find it through `VDA_OLD_BACKEND_DIR` (default `../Backend`). Point it at a checkout pinned at
   `bd54f35`, not at the NestJS code next to this folder, which may move on.
7. **Phases run in order.** Don't start a phase until the previous phase's gate is met (§5). Don't start a Phase 2
   module until the previous one is done (§6).
8. **When the old code is ambiguous, ask.** Don't guess at behaviour the contract or tests depend on.

---

## 2. Workspace layout

```
~/Documents/VDA/
├── Backend/              ← OLD NestJS backend. Reference only. Branch feature/sehat-saathi-clinical-review @ bd54f35
├── Frontend/             ← admin portal (React + Vite). Used to verify the switch-over
├── vda-mobile/           ← patient PWA (React + Capacitor). Used to verify the switch-over
├── ref_docs/             ← KT docs, meeting transcripts, the execution plan
└── vda-backend-fastapi/  ← THIS repo
```

- The reference commit is **`bd54f35`** on `feature/sehat-saathi-clinical-review`. `dev` is about 2 months behind;
  never use it. Before Phase 0, check that `git -C ../Backend rev-parse --short HEAD` prints `bd54f35`. If the old
  repo moves on later, any change there needs its own ticket here. Don't silently follow it.
- The old backend runs on port **3000**. This one runs on port **8000**. Both use the same Postgres and Redis during
  parity testing (connection settings are in `../Backend/.env`).
- Set `COMPOSE_PROJECT_NAME=vda-fastapi` in this repo's `.env`. The user has an unrelated Docker project called
  "backend", and an unset name has clashed with it before.

### Where things live in the old backend

| What | Old path (under `../Backend/`) |
|---|---|
| Bootstrap, global prefix, Swagger | `src/main.ts`, `src/app.module.ts` |
| Config and env names | `src/configuration/configuration.service.ts`, `src/configuration/env.validation.ts`, `.env.example` |
| Error format | `src/common/global-exception.filter.ts` |
| Guards | `src/auth/auth.guard.ts`, `src/auth/worker-role.guard.ts`, `src/prescriptions/worker-verification.guard.ts`, `src/escalation/clinical-escalation-access.guard.ts`, `src/common/guards/tenant-rate-limiter.guard.ts` |
| Entities and migrations (36) | `src/database/entities/`, `src/database/migrations/` |
| AI orchestrator (about 4,400 lines) | `src/ai/orchestration/ai-orchestrator.service.ts`, `approved-answers.ts`, `modular-prompt.builder.ts` |
| Safety | `src/safety/` (incl. `standard-messages.ts`) |
| Embeddings | `src/knowledge/providers/local/local-semantic-embedding.provider.ts` |
| Voice | `src/voice/` (Sravaani/Dhvaani + Sarvam providers) |
| Gemini / Sarvam clients | `src/ai/providers/` |
| Tests | `src/**/*.spec.ts` (57 files), `test/*.e2e-spec.ts` (11 suites, none load on the reference commit), `test/fixtures/` — **607 test definitions** (631 unit cases at run time once `.each` tables expand; e2e count pending, see `docs/PROGRESS.md`) |
| Chat replay tool (158 cases) | `scripts/replay-patient-questions.mjs` |
| Data model diagram | `docs/data-model-erd.md` |

---

## 3. Tech stack (decided)

- Python **3.12**, dependencies managed with **uv** (`pyproject.toml` + `uv.lock`)
- **FastAPI** + Uvicorn, **Pydantic v2**; settings are a hand-written port of ConfigurationService (`app/core/config.py`, see docs/decisions.md)
- **SQLAlchemy 2.0 async** + **asyncpg**, **pgvector** (python), **Alembic** (baseline stamp only)
- **redis.asyncio**, **PyJWT**, **bcrypt**
- **google-genai** for Gemini (API-key mode, same `GEMINI_API_KEY*` vars; this makes a later move to Vertex AI a config
  change). **httpx** for Sarvam, Sravaani, Dhvaani and any other HTTP call
- **onnxruntime** + tokenizer for embeddings (same quantized `all-MiniLM-L6-v2` ONNX file the old backend uses)
- **pytesseract**, **pypdf**, **mammoth**, **Pillow** for OCR and documents
- **firebase-admin** (push), hand-written `/metrics` text identical to the old MetricsService, **langsmith** (tracing, off when the key is blank)
- Quality: **ruff** (lint + format), **mypy** (strict on `app/`), **pytest**, **pytest-asyncio**, **pytest-cov**,
  httpx `AsyncClient`, **Schemathesis**, **oasdiff** (contract diff), **Playwright** (client smoke tests)

### NestJS → FastAPI translation rules

| NestJS | FastAPI |
|---|---|
| Module + controller | `app/modules/<name>/router.py` with one `APIRouter`, mounted under the same prefix |
| DTO (class-validator) | `Dto(...)` in the module's `dto.py`, decorators copied top to bottom (`app/core/validation.py` reproduces class-validator messages and order). Same field names and casing |
| Provider/service | Plain class in `service.py`, injected with `Depends()` |
| `@UseGuards(...)` | A dependency in `app/core/security/` with the same name and the same allow/deny rules |
| TypeORM entity | SQLAlchemy model in `models.py` mapped to the **existing** table and column names |
| `setInterval` timers | asyncio tasks started and stopped in the app `lifespan` |
| `HttpException` subclasses | Custom exceptions + handlers in `app/core/errors.py` that produce the old body |
| `ConfigService` getters | One `Settings` class. Same env var names, same defaults, same "empty means disabled" behaviour |

---

## 4. Repo layout

```
app/
  main.py                    # app factory, lifespan, global prefix /api/v1 (except /metrics), Swagger at /api/v1/docs
  core/                      # config.py, db.py, redis.py, errors.py, security/ (auth + guards), logging, metrics
  integrations/              # gemini.py, sarvam.py, sravaani.py, dhvaani.py, firebase.py, embeddings.py, ocr.py
  modules/<module>/          # router.py, schemas.py, service.py, models.py (one folder per old module)
contract/openapi.v1.json     # frozen contract (Phase 0)
golden/                      # recorded request/response pairs from the old backend (Phase 0)
parity/                      # diff harness, normaliser rules, expected_differences.yaml
tests/
  unit/  contract/  parity/  rag_regression/  safety/  e2e/
  traceability.csv           # one row per old Jest case → pytest node id → status
docs/
  PROGRESS.md                # phase/module status. Update at the end of every work session
  known-quirks.md            # odd old behaviour ported as-is (never fixed silently)
  decisions.md               # decisions made during the port, with date and who approved
alembic/                     # baseline only
Dockerfile  docker-compose.yml  .github/workflows/ci.yml  pyproject.toml  .env.example
```

---

## 5. Phases (in order, each ends at a gate)

### Phase 0 — Inventory and contract freeze  *(unblocks Story 1, the Flutter app)*

1. **Export the contract.** Start the old backend (`cd ../Backend && npm run build && node dist/main`) and download
   `http://localhost:3000/api/v1/docs-json`. The export is mostly incomplete: only 1 of 97 operations describes its
   response, only 16 request fields are annotated, and 8 endpoints take untyped bodies. Fill every gap from:
   the controller and service code, the DTO classes, what `../vda-mobile/src` and `../Frontend/src` actually send and
   read, and the golden recordings (step 2). Save the result as `contract/openapi.v1.json`. Every endpoint needs a
   request schema, success response schema(s), error responses and auth requirement.
2. **Record golden pairs.** Write `parity/record.py`, which calls every endpoint on the old backend (happy path,
   validation error, unauthorised, not found where relevant) and saves request + response + status to `golden/`.
   Also run the 158 replay cases from `scripts/replay-patient-questions.mjs` with Gemini/Sarvam responses captured
   (see check 3 in §7).
3. **Snapshot the schema.** `pg_dump --schema-only` into `contract/schema.sql`. This is the baseline for check 6.
4. **Traceability matrix.** List all Jest cases (file, describe, test name; 607 definitions) in `tests/traceability.csv` with
   empty pytest columns.
5. **Endpoint checklist.** Copy §6 into `docs/PROGRESS.md` as a checklist.

**Gate:** Harish (Flutter) and Akash (AI/RAG) have reviewed `contract/openapi.v1.json`. After the freeze, contract
changes need both of them to agree, recorded in `docs/decisions.md`.

### Phase 1 — Foundation

1. Project skeleton, `Settings` with the same env names as `../Backend/.env.example`, async DB session, Redis client.
2. Alembic initialised and `alembic stamp` at the current schema, with **no** migration files that change anything.
3. Error handlers reproducing `global-exception.filter.ts` exactly (status, `code`, `message`, any extra fields;
   check against golden error responses).
4. Auth:
   - Patient: phone + **mPIN** signup and login (team decision 2026-12-07, no OTP; today's contract uses a 4-digit `pin` field — keep it until the mPIN format is confirmed and recorded in `docs/decisions.md`), bcrypt (must verify existing `$2a$`/`$2b$` hashes), JWT with the
     same secret, algorithm, claims and 12-hour TTL, rotating refresh tokens with family revocation, lockout after
     5 failures for 15 minutes.
   - Staff: dev auth with the static tokens `${DEV_AUTH_TOKEN}`, `:admin` and `:medical-officer` via
     `POST /dev/auth/admin-login`, including the current behaviour when a password is unset.
   - All 5 guards as dependencies, including the rate limiter (it fails open today; keep that) and
     `Idempotency-Key` handling with the same Redis key names.
5. `/health`, `/health/liveness`, `/health/readiness`, `/metrics` (same metric names), Swagger at `/api/v1/docs`.
6. Dockerfile, docker-compose, CI skeleton (ruff, mypy, pytest).

**Gate:** the auth endpoints pass parity, and a token issued by either backend is accepted by the other.

### Phase 2 — Port modules (order in §6)

For each module, in order:
1. Read the old controller, service, DTOs, entities and **all** its spec files.
2. Write models, schemas, service and router.
3. Port its Jest cases to pytest and fill in `tests/traceability.csv`.
4. Run its parity checks against the old backend.
5. Mark it done in `docs/PROGRESS.md`.

**Module done =** all its pytest cases pass + its golden pairs match + it appears correctly in the contract diff.
Don't start the next module before then.

### Phase 3 — Tests and parity

1. Every row of `tests/traceability.csv` mapped and passing. Coverage of `app/` **≥ 80%**.
2. All 8 parity checks (§7) pass on the full system.
3. Any difference is fixed or listed in `parity/expected_differences.yaml` with a reason and an approver.

**Gate:** all 8 checks green.

### Phase 4 — Ship to QA and switch over

1. CI on every PR: ruff, mypy, pytest + coverage gate, Schemathesis, oasdiff against the frozen contract.
2. Deploy to QA next to the old backend, sharing Postgres and Redis. Integration test: start a session on one
   backend and continue it on the other.
3. Point the PWA (`VITE_API_BASE_URL` in `../vda-mobile/.env`) and the admin portal (`../Frontend/.env`) at this
   backend; run the Playwright smoke suite.
4. Rollback = point the base URL back. Write down the exact steps in `docs/rollback.md`.

**Gate:** stable on QA, then sign-off from Manoj.

---

## 6. Endpoints (97) and port order

All endpoints are under `/api/v1` except `/metrics`. `…` repeats the prefix of the first endpoint in the row.

| Order | Group | Endpoints | Notes |
|---|---|---|---|
| 1 | Health/root | `GET /`, `GET /health`, `GET /health/liveness`, `GET /health/readiness` | `/health` is defined twice in the old code; match what the running app actually returns |
| 1 | Staff auth | `POST /dev/auth/admin-login`, `GET /dev/auth/token` | |
| 1 | Patient auth | `POST /auth/signup`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/profile`, `PUT /auth/profile` | |
| 1 | Sessions | `POST /sessions`, `POST /sessions/:session_id/close` | `Idempotency-Key` required on create |
| 1 | Dev demo | `POST /dev/demo/session`, `GET/POST /dev/demo/patients`, `GET/PATCH/DELETE /dev/demo/patients/:id`, `POST …/patients/:id/session`, `GET /dev/demo/patient-selection`, `POST …/patient-selection/:id/session`, `GET /dev/demo/sessions/:sessionId/patient-context`, `POST /dev/demo/feedback` | **Used by the admin portal (`../Frontend/src/api/vda.ts`). Part of the contract. Port exactly.** |
| 1 | Follow-ups | `GET /sessions/:sessionId/follow-ups`, `POST …/follow-ups/:followUpId/attendance` | |
| 2 | Facilities | `GET /patient/facilities`, `GET /admin/facilities`, `POST /admin/facilities/import/structured`, `POST …/import/documents/:documentId`, `POST …/import/documents/:documentId/file` | Same filters and ranking SQL |
| 2 | Schemes | `GET /patient/schemes`, `GET /patient/schemes/:schemeId/eligibility`, `GET/POST /admin/schemes`, `GET /admin/schemes/:schemeId/eligibility` | Eligibility rules as pure functions |
| 3 | Medications | `GET /dev/demo/patients/:patientId/medications`, `POST …/:medicationId/confirm`, `GET …/medications/adherence/events`, `POST …/:medicationId/adherence`, `GET …/:medicationId/adherence/prompt-eligibility/:scheduledDate/:scheduleSlot` | Register `adherence/events` **before** `/:medicationId` |
| 3 | Push devices | `POST /mobile/push/devices`, `DELETE /mobile/push/devices` | 30-second flush loop becomes a lifespan task |
| 4 | Prescriptions | `POST/GET /dev/demo/patients/:patientId/prescriptions`, `POST …/prescriptions/:id/approve`, `POST/GET /sessions/:sessionId/prescriptions`, `GET …/prescriptions/current`, `POST /sessions/:session_id/prescription-context`, `GET /admin/prescriptions`, `GET …/:id`, `GET …/:id/source`, `POST …/:id/verify`, `POST …/:id/reject`, `POST …/:id/request-clearer-image` | Images stay as bytea; same Gemini vision prompt |
| 4 | Medical reports | `POST/GET /sessions/:sessionId/reports`, `GET …/reports/:id`, `GET …/:id/source`, `POST …/:id/confirm-replacement`, `DELETE …/:id` | |
| 5 | Knowledge admin | `POST/GET /admin/knowledge/documents`, `GET/PATCH/DELETE …/:id`, `POST …/:id/process`, `…/:id/approve`, `…/:id/publish`, `…/:id/supersede`, `POST /admin/knowledge/reindex`, `GET /admin/knowledge/search` | Same chunker settings; see the embeddings rule in §8 |
| 6 | Chat turns | `POST /sessions/:session_id/turns` | Port the orchestrator step by step with Akash: safety gate → approved answers → intent → RAG → post-generation check → judge gate |
| 7 | Escalations | `GET /admin/escalations`, `GET …/open-count`, `GET …/:id`, `POST …/:id/messages`, `POST …/:id/end-clinical-chat`, `PATCH …/:id/review`, `PATCH …/:id/response-review`, `GET /sessions/:sessionId/clinical-review`, `POST …/clinical-review/teleconsultation` | `createFromSafety` is never called on the live branch; port as is, log in known-quirks |
| 7 | Evaluation | `GET /admin/evaluation/rag-quality`, `GET …/dashboard-summary`, `POST …/rag-quality/run-controlled` | Same judge prompts and thresholds |
| 7 | Voice | `POST /voice/stt`, `POST /voice/tts` | Sravaani/Dhvaani first, Sarvam fallback, same payloads |
| 7 | Observability | `GET /metrics`, `GET /telemetry/traces`, `GET /telemetry/cost-summary` | Audit export timer becomes a lifespan task |
| 7 | ABDM callbacks | `POST /api/v3/hiu/consent/request/on-init`, `…/consent/request/notify`, `…/consent/on-fetch`, `…/health-information/on-request`, `…/data/notification` | Take the final paths (with or without the global prefix) from the running old app |

---

## 7. Parity checks — how "the same" is proven

| # | Check | How | Pass bar |
|---|---|---|---|
| 1 | Contract | `oasdiff breaking contract/openapi.v1.json <generated>` + Schemathesis against this app | 0 breaking diffs; no 5xx |
| 2 | Responses | `parity/replay.py` replays `golden/` against port 8000 and diffs JSON after normalising IDs, timestamps and tokens | 100% match on non-AI endpoints |
| 3 | AI pipeline | Gemini/Sarvam behind a record/replay layer (`PARITY_MODE=record|replay`) so both backends get identical model replies; compare intent, safety decision, approved-answer hit, retrieved chunk IDs, final text | Same on all 158 replay cases |
| 4 | Safety | Emergency and self-harm replay cases | **18/18 and 2/2. Never relax this.** |
| 5 | Embeddings/RAG | Embed every stored chunk with the old code and with Python on the same machine (`tools/check_embeddings.py`); fixed query set through both backends (decision 2026-12-08, Q23) | cosine ≥ 0.999 new vs old code; same chunks, order and scores |
| 6 | Database | Schema dump vs `contract/schema.sql`, row counts before and after a full run | Identical schema; no rows lost |
| 7 | Clients | PWA + admin portal pointed at port 8000, base URL is the only change; Playwright smoke suite | All flows pass |
| 8 | Tests | `tests/traceability.csv` + `pytest --cov=app` | every Jest case mapped and passing; ≥ 80% |

Normalisation rules for check 2 live in `parity/normalise.py`, and each rule has a comment saying why. Never add a
rule to make a real difference disappear.

---

## 8. Known traps (read before porting the module concerned)

- **Embeddings must match.** Use the exact quantized `Xenova/all-MiniLM-L6-v2` ONNX file, the same tokenizer, the
  same pooling and the same normalisation as `local-semantic-embedding.provider.ts`. Run check 5 **before**
  writing any search code. A mismatch fails silently: no error, just worse answers on the 928 stored chunks.
- **bcrypt.** Existing hashes come from bcryptjs. Verify a few real hashes in a test; nobody may need a PIN reset.
- **JWT.** Tokens from both backends must work in the other during QA (same secret, `alg`, claims, `exp`).
- **Gemini key rotation.** The old code rotates `GEMINI_API_KEY`, `GEMINI_API_KEY_1`..`_4` with
  `GEMINI_KEY_COOLDOWN_SECONDS`. Port it.
- **LangSmith.** Tracing switches on whenever `LANGCHAIN_API_KEY` is non-empty, whatever `LANGCHAIN_TRACING_V2`
  says. Keep that behaviour, and keep the key blank locally.
- **Route order.** FastAPI matches routes in registration order, so static segments go before `/{param}`.
- **JSON field names and nulls.** Match the old casing exactly, and whether a field is omitted or `null`.
- **Error mislabel.** When Gemini is missing, out-of-scope questions return `RATE_LIMITER_UNAVAILABLE`. That is a
  known quirk; port it and log it.
- **Tenant.** Local config uses tenant `00000000-0000-0000-0000-000000000000`. The old `seed.ts` creates a random
  UUID instead, so test fixtures must insert the fixed tenant.
- **Prescription images** go to Gemini unredacted today (a DPDP gap). Out of scope for parity. It is already
  flagged as a separate story; don't change it here.

---

## 9. Approved differences

Only the differences listed in `parity/expected_differences.yaml` may differ from the old backend. Each entry needs:
endpoint, what differs, reason, approver, date.

**Access hardening (recommended; pending Manoj's sign-off):** in the old backend a logged-in patient can reach
`/admin/knowledge/*`, `/admin/evaluation/*`, `/admin/escalations` and `/dev/demo/*` admin actions, and
`/telemetry/traces` needs no login. The plan is to keep paths and payloads identical but require staff tokens on
admin routes and a login on telemetry. **Do it like this:** port the guards faithfully first, so parity is proven.
Then apply the hardening as one separate, clearly titled change after sign-off is recorded in `docs/decisions.md`,
with the entries added to `expected_differences.yaml`. Never mix it into a module port.

---

## 10. Commands

```bash
uv sync                                   # install
uv run uvicorn app.main:app --port 8000 --reload
uv run ruff check . && uv run ruff format --check .
uv run mypy app
uv run pytest --cov=app --cov-fail-under=80
uv run python parity/replay.py            # check 2 (old backend must be running on :3000)
oasdiff breaking contract/openapi.v1.json http://localhost:8000/api/v1/openapi.json
```

Old backend, for recording and parity: `cd ../Backend && docker compose up -d postgres redis && npm run build && node dist/main`.
Tests use a separate test database created from `contract/schema.sql`, never the dev data.

---

## 11. Working conventions

- Small, reviewable changes: one module or one foundation piece at a time (when the user asks for commits, one
  commit per module, with the module and phase in the message).
- Update `docs/PROGRESS.md` at the end of every session (phase, module, what's done, what's next, blockers).
- Every ported function carries a comment pointing at its source, e.g. `# ported from src/schemes/scheme-eligibility.service.ts`.
- Never commit `.env` or secrets. `.env.example` lists every variable with no values.
- **Never commit or push until the user explicitly says so.** Leave changes uncommitted in the working tree.
  The same goes for creating GitHub repos, branches on a remote, or PRs.
- Out of scope (refuse politely and point to a new story): OTP, streaming, new endpoints, schema redesign,
  Vertex AI migration, PII redaction changes, Flutter app work (Story 1), proactive notifications (Story 3).
