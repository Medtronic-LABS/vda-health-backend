# VDA Backend (FastAPI)

Python/FastAPI backend for VDA (Sehat Saathi). It replaces the earlier NestJS backend: the **same API** (97
operations under `/api/v1`) on the **same PostgreSQL + Redis**, so the apps need no change.

- Ported from the NestJS code at commit `bd54f35` with no logic changes. Old behaviour that looks wrong is kept on
  purpose and listed in [`docs/known-quirks.md`](docs/known-quirks.md).
- The API description is served by the running backend at `/api/v1/docs` (and `/api/v1/docs-json`), as before.

## First-time setup

These steps take a new machine from nothing to a working backend with test data, in about 10 minutes. All commands
run from the **repository root** unless a step says otherwise.

**You need:** git, and Docker with Compose v2 (`docker compose version` works). Nothing else: Python and its
packages are installed inside the Docker image. The Docker files are at the repository root, laid out as the NestJS
backend's were: services `postgres`, `redis` and `app`, ports 5433, 6379 and 3000.

### 1. Get the code and settings

```bash
git clone https://github.com/Medtronic-LABS/vda-health-backend.git
cd vda-health-backend
git checkout feature/sehat-saathi-fastapi
cp .env.example .env
```

`.env` works as copied for a local setup; step 4 fills in the tenant ids. Things worth knowing:

- It uses the same variable names as the NestJS backend, so an existing NestJS `.env` works as it is.
- The AI services are off (`AI_PROVIDER_ENABLED=false`, `SARVAM_ENABLED=false`). See step 7 to switch them on.
- Set `LANGCHAIN_TRACING_V2=false` unless you have a LangSmith key. Otherwise the log fills with LangSmith 403
  warnings; they do no harm.
- `DB_HOST`/`DB_PORT`/`REDIS_HOST`/`REDIS_PORT` in `.env` are for running outside Docker. Inside Docker,
  `docker-compose.yml` sets them itself.

### 2. Start the database and Redis

```bash
docker compose up -d postgres redis
```

### 3. Create the tables

```bash
docker compose run --rm app alembic upgrade head
```

The first run builds the Docker image, which takes a few minutes. The migration builds exactly the schema the NestJS
backend's 36 migrations built. It records them in the same `migrations` table NestJS used and runs only those still
missing, so it is safe to run every time:

- on an empty database, it builds the full schema;
- on a database the NestJS backend already migrated, it changes nothing;
- on a database a few NestJS migrations behind, it applies only the missing ones.

It stops without changing anything if the database has a NestJS migration it does not know. Downgrading is refused.

### 4. Load the seed data

These are the same seed tools and data the NestJS backend shipped, ported so they insert exactly the same rows.

First, the development tenant and clinician user (NestJS `npm run seed:run`). It creates the tenant "VDA Dev Tenant"
and the user `clinician@vdahealth.in`. Running it again changes nothing.

```bash
docker compose run --rm --no-deps app python -m app.seed.dev_tenant
```

It prints `Tenant created with ID: <id>` (or `Tenant already exists with ID: <id>`). Put that id in `.env` in three
places: the tenant mobile sign-ups join, the tenant the admin panel works in, and the tenant the IPHS seed loads into.

```bash
TENANT=<the printed id>
sed -i "s/^MOBILE_AUTH_TENANT_ID=.*/MOBILE_AUTH_TENANT_ID=$TENANT/; s/^DEV_AUTH_TENANT_ID=.*/DEV_AUTH_TENANT_ID=$TENANT/" .env
echo "IPHS_SEED_TENANT_ID=$TENANT" >> .env
```

(On macOS use `sed -i ''`.) Then load the IPHS 2022 guideline knowledge base (NestJS `scripts/iphs-seed/seed-ec2.cjs`):
three documents with 928 chunks and their embeddings, from `backend-fastapi/app/seed/iphs-2022-records.json`:

```bash
docker compose run --rm --no-deps app python -m app.seed.iphs check    # what is there already; "readyToApply": true
docker compose run --rm --no-deps app python -m app.seed.iphs apply    # insert, in one transaction
docker compose run --rm --no-deps app python -m app.seed.iphs verify   # "allThreeActiveAndEmbedded": true
```

`apply` inserts nothing if any of the three documents is already there. `remove-conflict <document-id> <checksum>`
removes a failed or stuck upload of one of them; see the top of `app/seed/iphs.py`.

### 5. Start the backend

```bash
docker compose up -d --build app
curl -s --retry 15 --retry-all-errors --retry-delay 2 http://localhost:3000/api/v1/health   # waits while it starts
```

Expect `{"status":"ok","services":{"database":"healthy","redis":"healthy"}}`. The API description is at
http://localhost:3000/api/v1/docs.

After changing `.env`, run `docker compose up -d app` again: it recreates the container with the new settings. A
plain `docker compose restart` does not reread `.env`.

### 6. Check that it works

Sign up a test patient, log in, and send an emergency message:

```bash
B=http://localhost:3000/api/v1
curl -s -X POST $B/auth/signup -H 'Content-Type: application/json' \
  -d '{"fullName":"Test Patient","phone":"9000000001","pin":"4826","age":40,"gender":"male","state":"Haryana","district":"Faridabad"}'
TOKEN=$(curl -s -X POST $B/auth/login -H 'Content-Type: application/json' -d '{"phone":"9000000001","pin":"4826"}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["token"])')
SESSION=$(curl -s -X POST $B/sessions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" -d '{"speaker":"self","locale_hint":"hi"}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["session_id"])')
curl -s -X POST $B/sessions/$SESSION/turns -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" -d '{"speaker":"self","input_text":"I have severe chest pain and cannot breathe"}'
```

The signup returns a token. The last reply has `"response_type":"escalation"` and tells the patient to call 108 or 112:
emergencies are handled by rules, without AI. (Nearby hospitals are listed too once facility data is loaded; the
seed data has none.)

With the AI off, an ordinary question ("mujhe bukhar hai") gets a 503 with the code `RATE_LIMITER_UNAVAILABLE`. That
is expected and the same as the NestJS backend: the code is misleading, and Redis is fine. Step 7 switches the AI on.

**Admin panel login:** user ID `admin` (administrator) or `doctor` (medical officer, reviews prescriptions). While
`VDA_ADMIN_PASSWORD` and `VDA_DOCTOR_PASSWORD` are empty, any non-empty password is accepted, as in the NestJS
backend. Set both on any server other people can reach.

### 7. Connect the apps and switch on the AI

- **Admin panel** (`vda-ui` repository): set `VITE_API_BASE_URL=http://localhost:3000/api/v1`.
- **Mobile app** (`vda-mobile`): set `VITE_API_BASE_URL=http://localhost:3000`, without `/api/v1`.
- **AI answers:** in `.env` set `AI_PROVIDER_ENABLED=true` and real `GEMINI_API_KEY_1` (up to `_4`); the example's
  `your_key_here` is only a placeholder.
- **Speech:** set `SARVAM_ENABLED=true` and `SARVAM_API_KEY`.

Then run `docker compose up -d app`.

### Other ways to run it

**Fuller test data.** For the fuller data the parity tests use (more patients, facilities, prescriptions), restore
their snapshot into the empty database instead of steps 3 and 4. It already contains the schema.

```bash
docker exec -i vda_postgres_dev pg_restore -U postgres -d vda_health --no-owner < backend-fastapi/golden/seed.dump
```

**Without Docker for the backend itself.** This needs [uv](https://docs.astral.sh/uv/), which installs Python 3.12
itself. Postgres and Redis still come from step 2. Run these from `backend-fastapi/`; `.env`'s `localhost` and port
5433 are right here.

```bash
ln -s ../.env .env      # once: use the root settings
uv sync
uv run alembic upgrade head
uv run python -m app.seed.dev_tenant   # first time only; then step 4's IPHS commands with "uv run" in place of "docker compose run --rm --no-deps app"
uv run uvicorn app.main:app --port 3000
```

**Troubleshooting**

| Symptom | Cause and fix |
|---|---|
| `Bind for 0.0.0.0:5433 failed: port is already allocated` (or 6379, 3000) | Another Postgres, Redis or backend is using the port. Stop it, or change the left-hand port in `docker-compose.yml`. |
| `IPHS seed stopped: IPHS_SEED_TENANT_ID differs from MOBILE_AUTH_TENANT_ID.` | Step 4: put the same tenant id in both. |
| Sign-up fails with `INVALID_REQUEST` although the request is right | `MOBILE_AUTH_TENANT_ID` is not the seeded tenant id; redo step 4, then `docker compose up -d app`. |
| Admin panel shows no documents or patients | `DEV_AUTH_TENANT_ID` is not the seeded tenant id; redo step 4, then `docker compose up -d app`. |
| Chat questions return 503 `RATE_LIMITER_UNAVAILABLE` | The AI is off; see steps 6 and 7. |

## Deploying in place of the NestJS backend (EC2)

Production runs in Docker on one shared EC2 server. The VDA containers are `vda_backend_dev`, `vda_postgres_dev`,
`vda_redis_dev` and `vda_ui_dev`; other applications' containers run there too. So:

- **never** run `docker compose down` or `docker system prune`;
- always deploy with `--no-deps`, so only the API container is touched.

The FastAPI backend is the `app` service (container `vda_backend_dev`, port 3000), as the NestJS one was. So
`https://vda-api.mdtlabs.org` needs no change. On the server, in `~/vda/backend`, with its existing `.env` unchanged:

```bash
git fetch origin
git checkout feature/sehat-saathi-fastapi        # or the branch it is merged into
git pull
docker compose run --rm --no-deps app alembic upgrade head   # migrations; on the NestJS-migrated database: no changes
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --no-deps --build app   # rebuilds and restarts only the API
curl -s https://vda-api.mdtlabs.org/api/v1/health            # expect "status":"ok", database and redis "healthy"
curl -s https://vda-api.mdtlabs.org/api/v1/health/version    # confirms the FastAPI backend is live (see below)
```

`/api/v1/health/version` is a temporary deployment check that the NestJS backend does not have. It returns
`"backend":"fastapi"`, the deployed `commit` (from `GIT_COMMIT`; `unknown` if that was not set) and
`"databaseMigration":"0001_baseline"` once the migration has run. The NestJS backend answers it with a not-found error.
It is left out of the API description, so `/api/v1/docs-json` is unchanged.

- **Database:** on a database NestJS already migrated, Alembic changes no tables or data. It only adds its one-row
  `alembic_version` table.
- **Postgres and Redis** keep running with their data.
- **Rollback:** check out the previous commit (the NestJS backend) and run the `up -d --no-deps --build app` line
  again. The schema is the same, and NestJS ignores `alembic_version`, so nothing in the database needs undoing.
- **Server `.env`:** stays as it is. It needs real AI keys; the example file's `GEMINI_API_KEY_1=your_key_here` is only
  a placeholder. The compose file now sets the ports inside the Docker network itself.
- **Unaffected:** the admin portal (`vda_ui_dev`, deployed separately from `~/vda/ui`) and the Android app.

## Tests

From `backend-fastapi/`, after `uv sync`:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy app
uv run pytest tests/unit                     # no database needed
```

The full suite (integration tests and the full parity replay) needs the disposable parity database and Redis:

```bash
parity/reset_env.sh                          # creates database vda_parity and Redis on port 6380; never touches vda_health
uv run pytest --cov=app
```

## Parity: proving it behaves like the old backend

`parity/` replays recorded NestJS-backend requests and replies (`golden/`, 476 steps) against this backend and
compares them field by field. Recorded Gemini and Sarvam answers (cassettes) are replayed, so the check is about our
code, not the AI's wording. See [`parity/README.md`](parity/README.md). Many unit tests also compare against outputs
recorded from the NestJS code (`tests/fixtures/*_old_backend.json`); `tests/traceability.csv` maps each NestJS Jest
case to its Python test.

## Where things are

| Path | What |
|---|---|
| `app/main.py` | App setup, middleware, routers |
| `app/core/` | Config, database, errors, auth guards, JS-compatible JSON and text helpers |
| `app/modules/` | One folder per feature (sessions, chat, facilities, reports, voice, abdm, ...) |
| `app/integrations/` | Gemini, embeddings, cassettes |
| `docs/known-quirks.md` | Old behaviour kept on purpose |
| `parity/`, `golden/` | Parity harness and recordings |
| `tests/` | Unit, integration and ported Jest/e2e tests |
| `tools/check_embeddings.py` | Re-embeds stored knowledge chunks and compares them with the stored vectors |
