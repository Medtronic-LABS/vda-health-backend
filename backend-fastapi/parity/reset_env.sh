#!/usr/bin/env bash
# Reset the parity environment to the fixed starting state used by every record/replay run.
#   - Postgres: database `vda_parity` in the vda_postgres_dev container, restored from golden/seed.dump
#   - Redis: dedicated container `vda_parity_redis` on port 6380, flushed
# Usage: parity/reset_env.sh [--snapshot]   (--snapshot re-creates golden/seed.dump from vda_health first)
set -euo pipefail
cd "$(dirname "$0")/.."
PG=vda_postgres_dev
if [[ "${1:-}" == "--snapshot" ]]; then
  docker exec "$PG" pg_dump -U postgres -d vda_health -Fc > golden/seed.dump
  echo "snapshot written: golden/seed.dump"
fi
docker exec "$PG" psql -U postgres -qc "DROP DATABASE IF EXISTS vda_parity WITH (FORCE)" -c "CREATE DATABASE vda_parity"
docker exec -i "$PG" pg_restore -U postgres -d vda_parity --no-owner < golden/seed.dump
docker exec -i "$PG" psql -U postgres -d vda_parity -q -v ON_ERROR_STOP=1 < parity/fixtures.sql
if ! docker ps --format '{{.Names}}' | grep -qx vda_parity_redis; then
  docker rm -f vda_parity_redis >/dev/null 2>&1 || true
  PW="$(grep -E '^REDIS_PASSWORD=' "${VDA_OLD_BACKEND_DIR:-../Backend}/.env" | cut -d= -f2- || true)"
  docker run -d --name vda_parity_redis -p 6380:6379 redis:7-alpine \
    redis-server ${PW:+--requirepass "$PW"} >/dev/null
  sleep 1
fi
PW="$(grep -E '^REDIS_PASSWORD=' "${VDA_OLD_BACKEND_DIR:-../Backend}/.env" | cut -d= -f2- || true)"
docker exec vda_parity_redis redis-cli ${PW:+-a "$PW"} --no-auth-warning FLUSHALL >/dev/null
echo "parity env reset: db=vda_parity redis=:6380"
