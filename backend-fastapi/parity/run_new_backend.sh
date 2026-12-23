#!/usr/bin/env bash
# Start the NEW FastAPI backend on :8000 against the parity database and Redis, with the same overrides as
# parity/run_old_backend.sh, so replay runs compare like with like.
#
# AI calls are answered from the golden cassettes recorded by the old backend (PARITY_AI_MODE=replay, the default
# here): a hit proves the new backend sent the same prompt, and both backends then see identical model replies.
# Restart this process before each full replay: repeated identical calls are numbered per process.
set -euo pipefail
PARITY_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PARITY_DIR/.."
export PORT=8000 DB_DATABASE=vda_parity REDIS_PORT=6380
export MOBILE_AUTH_MAX_REQUESTS=100000 RATE_LIMIT_TENANT_MAX_REQUESTS=100000 RATE_LIMIT_SESSION_MAX_REQUESTS=100000
export PARITY_AI_MODE="${PARITY_AI_MODE:-replay}"
export PARITY_AI_DIR="${PARITY_AI_DIR:-$PARITY_DIR/../golden/ai_cassettes}"
export AI_PROVIDER_ENABLED=true SARVAM_ENABLED=true
export SARVAM_SAARAS_STT_MODEL=saaras:v3 SARVAM_BULBUL_TTS_MODEL=bulbul:v3
export GEMINI_API_KEY_1="${PARITY_GEMINI_API_KEY_1:-}"
exec uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log
