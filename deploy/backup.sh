#!/usr/bin/env bash
# Nightly backup: database dump + prescription photos, uploaded to S3 encrypted with KMS (the server's IAM role is
# used; no keys on the server). Keep 30 days with an S3 lifecycle rule on the prefix (README "Backups").
# Run from the deploy folder: ./backup.sh   (cron / systemd timer: README)
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a
: "${BACKUP_BUCKET:?set BACKUP_BUCKET in .env}" "${BACKUP_KMS_KEY_ID:?set BACKUP_KMS_KEY_ID in .env}"
PREFIX=${BACKUP_PREFIX:-sehat-rx}
COMPOSE=(docker compose -f docker-compose.prod.yml --env-file .env)
stamp=$(date -u +%Y-%m-%dT%H%M%SZ)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

"${COMPOSE[@]}" exec -T db pg_dump -U postgres -d sehat -Fc > "$tmp/db.dump"
"${COMPOSE[@]}" exec -T app tar -C /app/data -czf - rx > "$tmp/photos.tar.gz"

for f in db.dump photos.tar.gz; do
  aws s3 cp "$tmp/$f" "s3://$BACKUP_BUCKET/$PREFIX/$stamp/$f" --sse aws:kms --sse-kms-key-id "$BACKUP_KMS_KEY_ID" --only-show-errors
done
echo "Backup $stamp uploaded to s3://$BACKUP_BUCKET/$PREFIX/$stamp/ ($(du -sh "$tmp" | cut -f1))"
