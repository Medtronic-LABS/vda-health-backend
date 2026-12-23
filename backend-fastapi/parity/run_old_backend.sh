#!/usr/bin/env bash
# Start the OLD NestJS backend for recording, on port 3001, against the parity database and Redis.
# Rate limits are raised so a long scenario run is not cut off by the login limiter (10/min by default).
# The limiter itself is covered by dedicated tests, not by the golden recordings.
set -euo pipefail
PARITY_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${VDA_OLD_BACKEND_DIR:-$PARITY_DIR/../../Backend}"  # old NestJS checkout pinned at bd54f35
export PORT=3001 DB_DATABASE=vda_parity REDIS_PORT=6380
export MOBILE_AUTH_MAX_REQUESTS=100000 RATE_LIMIT_TENANT_MAX_REQUESTS=100000 RATE_LIMIT_SESSION_MAX_REQUESTS=100000
# Recording real AI (PARITY_AI_MODE=record) needs the providers switched on, whatever the dev .env says.
if [[ -n "${PARITY_AI_MODE:-}" ]]; then
  export AI_PROVIDER_ENABLED=true SARVAM_ENABLED=true
  # .env.example ships model names Sarvam rejects; use the code defaults (the models named in the KT).
  export SARVAM_SAARAS_STT_MODEL=saaras:v3 SARVAM_BULBUL_TTS_MODEL=bulbul:v3
fi
# A template placeholder in GEMINI_API_KEY_1 would shadow GEMINI_API_KEY (numbered keys win); blank it unless set.
export GEMINI_API_KEY_1="${PARITY_GEMINI_API_KEY_1:-}"
# Record from a FRESH process with an empty PARITY_AI_DIR: repeated identical AI calls are numbered per process
# (-1, -2, ...), and a long-running process would continue an earlier run's numbering.
export PARITY_AI_DIR="${PARITY_AI_DIR:-$PARITY_DIR/../golden/ai_cassettes}"
exec node ${PARITY_AI_MODE:+-r "$PARITY_DIR/ai_cassette.cjs"} dist/main
