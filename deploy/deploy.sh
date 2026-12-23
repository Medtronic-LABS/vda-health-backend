#!/usr/bin/env bash
# Deploy one image tag on the server, wait until it is healthy, roll back to the previous tag if it is not.
#   ./deploy.sh <image>          e.g. ./deploy.sh ghcr.io/<owner>/<repo>/sehat-rx:sha-abc1234
#   ./deploy.sh --rollback       go back to the previously deployed image
# Run from the deploy folder (next to docker-compose.prod.yml and .env). Called by GitHub Actions through AWS SSM,
# or by hand. Keeps a history of deployed images in .deployed (one per line, newest last).
set -euo pipefail
cd "$(dirname "$0")"
COMPOSE=(docker compose -f docker-compose.prod.yml --env-file .env)
HIST=.deployed

set_image() { # write APP_IMAGE into .env (the only line deploy.sh changes)
  if grep -q '^APP_IMAGE=' .env; then sed -i.bak "s#^APP_IMAGE=.*#APP_IMAGE=$1#" .env && rm -f .env.bak; else echo "APP_IMAGE=$1" >> .env; fi
}
healthy() { # app container reports healthy within ~2 minutes
  for _ in $(seq 1 24); do
    s=$(docker inspect -f '{{.State.Health.Status}}' "$("${COMPOSE[@]}" ps -q app)" 2>/dev/null || echo none)
    [ "$s" = healthy ] && return 0
    sleep 5
  done
  return 1
}

if [ "${1:-}" = "--rollback" ]; then
  prev=$(tail -n 2 "$HIST" 2>/dev/null | head -n 1)
  [ -n "$prev" ] || { echo "No previous image in $HIST"; exit 1; }
  target=$prev
else
  target=${1:?usage: ./deploy.sh <image> | --rollback}
fi

current=$(grep '^APP_IMAGE=' .env | cut -d= -f2- || true)
echo "Deploying $target (was: ${current:-none})"
set_image "$target"
"${COMPOSE[@]}" pull app || docker image inspect "$target" >/dev/null   # a locally built image is fine too
"${COMPOSE[@]}" up -d
if healthy; then
  if [ "${1:-}" = "--rollback" ]; then sed -i.bak '$d' "$HIST" && rm -f "$HIST.bak"; else echo "$target" >> "$HIST"; fi
  docker image prune -f >/dev/null
  echo "OK: $target is healthy"
else
  echo "Not healthy; rolling back to ${current:-nothing}"
  if [ -n "$current" ]; then set_image "$current"; "${COMPOSE[@]}" up -d; fi
  exit 1
fi
