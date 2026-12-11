# VDA Backend (FastAPI)

Python/FastAPI rebuild of the VDA (Sehat Saathi) NestJS backend in the parent folder. It serves the **same API**
(contract v1.0.1, 97 operations under `/api/v1`) on the **same PostgreSQL + Redis**, so an app switches between the
two backends by changing only the base URL.

- Ported from the NestJS code at commit `bd54f35`, with no logic changes. Old behaviour that looks wrong is kept on
  purpose and listed in [`docs/known-quirks.md`](docs/known-quirks.md).
- The NestJS code next to this folder is not changed or used by anything in here, and the NestJS build, tests and
  Docker image ignore this folder.
- Status: see [`docs/PROGRESS.md`](docs/PROGRESS.md). Not deployed yet.

## Run it locally

Needs Docker, [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 itself) and, for a fresh database, Node 20+.

**1. Database and Redis.** Use the NestJS compose file in the repo root (Postgres + pgvector on port 5433, Redis on
6379):

```bash
docker compose up -d postgres redis          # from the repo root
```

**2. Schema (fresh database only).** The tables are owned by the NestJS TypeORM migrations; this backend never
creates or changes them. On an empty database, run them once from the repo root:

```bash
npm ci && npm run migration:run              # optional demo data: npm run seed:run
```

Do not run `alembic upgrade` or `alembic stamp` (see the note in `alembic.ini`).

**3. Configure.** The variable names are the same as the NestJS `.env`, so you can copy it:

```bash
cd backend-fastapi
cp ../.env .env                              # or: cp .env.example .env and fill it in
```

Real environment variables override `.env`, as in NestJS. Gemini, Sarvam, ABDM and LangSmith are called only when
their keys and `*_ENABLED` flags are set.

**4. Start.**

```bash
uv sync
uv run uvicorn app.main:app --port 8000
```

Or with Docker: `docker compose up --build` in this folder (it reaches Postgres and Redis on the host).

Check it: `curl http://localhost:8000/api/v1/health/liveness`. Point an app at `http://<host>:8000/api/v1`.
Logins, tokens and dev auth (`DEV_AUTH_*`) work exactly as on the NestJS backend, and tokens from one backend are
accepted by the other.

## Tests

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy app
uv run pytest tests/unit                     # no database needed
```

The full suite (integration tests and the full parity replay) needs the disposable parity database and Redis:

```bash
parity/reset_env.sh                          # creates database vda_parity and Redis on port 6380; never touches vda_health
VDA_OLD_BACKEND_DIR=.. uv run pytest --cov=app
```

`VDA_OLD_BACKEND_DIR` points at the NestJS code at `bd54f35`; a few tests read its test images. `..` works while the
parent folder is still at that commit; otherwise use a separate checkout of `bd54f35`.

## Parity: proving it behaves like the old backend

`parity/` replays recorded old-backend requests (`golden/`, 476 steps) against this backend and compares the replies
field by field. Recorded Gemini and Sarvam answers (cassettes) are replayed, so the check is about our code, not the
AI's wording. See [`parity/README.md`](parity/README.md).

## Where things are

| Path | What |
|---|---|
| `app/main.py` | App setup, middleware, routers |
| `app/core/` | Config, database, errors, auth guards, JS-compatible JSON and text helpers |
| `app/modules/` | One folder per NestJS module (sessions, chat, facilities, reports, voice, abdm, ...) |
| `app/integrations/` | Gemini, embeddings, cassettes |
| `contract/` | The API contract (`openapi.v1.json`, frozen versions, `ERRATA-v1.0.2.md`) |
| `docs/` | Progress, decisions, known quirks, migration guide, parity reports |
| `parity/`, `golden/` | Parity harness and recordings |
| `tests/` | Unit, integration and ported NestJS Jest/e2e tests (`tests/traceability.csv` maps each Jest case) |
