# VDA Health Backend

The backend for VDA (Sehat Saathi) is the Python/FastAPI app in [`backend-fastapi/`](backend-fastapi/).

**Setting it up for the first time?** Follow [First-time setup](backend-fastapi/README.md#first-time-setup) in its
README: Docker only, about 10 minutes, and it ends with test data loaded and a check that everything works. The same
README covers deploying to the server and running the tests.

The Docker files at this level (`Dockerfile`, `docker-compose.yml`, `.dockerignore`, `.env.example`) keep the
layout the NestJS backend used: services `postgres`, `redis` and `app`, port 3000, settings from `.env`. The deploy
routine stays `docker compose up -d --no-deps --build app`. Migrations, run by hand as before, are now
`docker compose run --rm --no-deps app alembic upgrade head`.

[`services/`](services/) holds the self-hosted helper services the backend can call: SraVaani speech-to-text,
DhVaani text-to-speech, and a standalone RAGAS benchmark evaluator.

The earlier NestJS backend was replaced by the FastAPI one with the same API. Its code is in this repository's
history (branch `feature/sehat-saathi-clinical-review`, commit `bd54f35`).
