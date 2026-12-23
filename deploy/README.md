# Deploying the prescription service (pilot)

The pilot runs the **prescriptions-only** app (`FEATURES=rx`): the ANM / MO review screen (`/verify`), the prescription
APIs for staff and the patient app, the privacy gateway (local OCR) and the Gemini reader. The document chat part is
switched off, so no Docling, PyTorch or BGE-M3 is in the image.

One server runs three containers (`docker-compose.prod.yml`):

| Container | What it does | Reachable from outside |
|---|---|---|
| `caddy` | HTTPS with free automatic certificates (Let's Encrypt), security headers, upload limit | yes: ports 80, 443 |
| `app` | the FastAPI app, from the image built by GitHub Actions (`Dockerfile.rx`) | no (through Caddy only) |
| `db` | PostgreSQL 16 (pgvector image: the shared schema has a vector column) | no |

Measured locally (2026-12-23): image 734 MB (full POC image about 2.9 GB plus 3 GB of models); memory idle app 57 MB,
about 290 MB while processing a photo, database about 70 MB, Caddy about 15 MB. A server with 2 GB of memory is
enough for the pilot; 4 GB leaves room.

Files in this folder:

| File | Purpose |
|---|---|
| `docker-compose.prod.yml` | the three containers, volumes, health checks, restart, log rotation, memory limits |
| `Caddyfile` | HTTPS for `DOMAIN`, security headers, upload size limit |
| `.env.example` | every setting; copy to `.env` on the server (never commit `.env`) |
| `deploy.sh` | deploy an image tag, wait until healthy, roll back automatically if not; `--rollback` by hand |
| `backup.sh` | nightly database dump + photos to S3, encrypted with KMS |

## 1. First-time server set-up (Ubuntu 22.04 / 24.04)

Run on the server as the deploy user (default `ubuntu`).

```bash
# Docker Engine + compose plugin (official convenience script; or follow docs.docker.com/engine/install/ubuntu)
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker
docker compose version

# AWS CLI (for backups and SSM); the instance's IAM role gives it access, no keys on the server
sudo snap install aws-cli --classic

# Firewall: only SSH (or none, if you use SSM Session Manager), HTTP and HTTPS
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp && sudo ufw enable
# The AWS security group must also allow 80 and 443 from anywhere, and nothing else from the internet.

# The deploy files (only this folder is needed on the server)
sudo mkdir -p /opt/sehat && sudo chown $USER /opt/sehat
#   copy deploy/ to /opt/sehat/deploy (scp, or git clone the branch with a read-only deploy key)
cd /opt/sehat/deploy && cp .env.example .env && chmod 600 .env
```

**DNS:** add an A record for the domain pointing to the server's public IP (an Elastic IP, so it does not change).
Caddy gets the certificate on first start once the record resolves.

**Settings (`.env`):** fill in `DOMAIN`, `POSTGRES_PASSWORD`, `ADMIN_TOKEN` (`openssl rand -base64 32`),
`GEMINI_API_KEY`, and the backup settings. To keep secrets out of files you type by hand, store them in AWS Secrets
Manager or SSM Parameter Store and write `.env` from there, for example:

```bash
aws ssm get-parameter --name /sehat/prod/GEMINI_API_KEY --with-decryption --query Parameter.Value --output text
```

The app refuses to start in production if `ADMIN_TOKEN` (24+ characters), `GEMINI_API_KEY` or a real database password
is missing; compose also stops with a message naming the missing setting.

**Registry login (GHCR only):** if the image is on GitHub's registry and the package is private, log in once with a
read-only token (a GitHub token with `read:packages`): `echo <token> | docker login ghcr.io -u <user> --password-stdin`.
With Amazon ECR instead, the instance role needs `ecr:GetAuthorizationToken` and pull rights, and no token is stored.

## 2. First deploy

```bash
cd /opt/sehat/deploy
./deploy.sh ghcr.io/<owner>/<repo>/sehat-rx:sha-<commit>     # the tag GitHub Actions printed
curl -fsS https://<domain>/healthz                            # {"status":"ok"}
```

Then open `https://<domain>/verify`, sign in with `ADMIN_TOKEN`, and upload a test photo through the patient API.

## 3. Updates and rollback

* **Normal path:** push to the branch → GitHub Actions checks, builds and pushes the image → a reviewer approves the
  `production` environment → the deploy job runs `deploy.sh <new image>` on the server through SSM and checks
  `https://<domain>/healthz`.
* `deploy.sh` waits up to 2 minutes for the app to be healthy; if not, it puts the previous image back by itself.
* **Roll back by hand:** `./deploy.sh --rollback` (the previous image in `.deployed`), or `./deploy.sh <older tag>`.
* The database schema is updated by the app at start-up (`CREATE ... IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`), so
  rolling back the image never needs a database rollback.

## 4. Backups and restore

`backup.sh` writes `s3://$BACKUP_BUCKET/$BACKUP_PREFIX/<UTC time>/db.dump` (PostgreSQL custom format) and
`photos.tar.gz` (all prescription photos), encrypted with the KMS key. Run it nightly:

```bash
# /etc/systemd/system/sehat-backup.service
[Unit]
Description=Sehat Saathi nightly backup
[Service]
Type=oneshot
User=ubuntu
ExecStart=/opt/sehat/deploy/backup.sh

# /etc/systemd/system/sehat-backup.timer
[Unit]
Description=Run the Sehat Saathi backup every night
[Timer]
OnCalendar=*-*-* 21:30:00 UTC
Persistent=true
[Install]
WantedBy=timers.target
```

`sudo systemctl daemon-reload && sudo systemctl enable --now sehat-backup.timer`
(or cron: `30 21 * * * /opt/sehat/deploy/backup.sh >> /var/log/sehat-backup.log 2>&1`; 21:30 UTC = 03:00 IST).

**Keep 30 days:** add an S3 lifecycle rule on the prefix (expire after 30 days), e.g.
`aws s3api put-bucket-lifecycle-configuration --bucket <bucket> --lifecycle-configuration '{"Rules":[{"ID":"sehat-30d","Filter":{"Prefix":"sehat-rx/"},"Status":"Enabled","Expiration":{"Days":30}}]}'`.
Block public access on the bucket and turn on versioning.

**Restore** (replaces the current data; stop the app first):

```bash
cd /opt/sehat/deploy
aws s3 cp s3://<bucket>/sehat-rx/<time>/db.dump /tmp/db.dump
aws s3 cp s3://<bucket>/sehat-rx/<time>/photos.tar.gz /tmp/photos.tar.gz
docker compose -f docker-compose.prod.yml --env-file .env stop app
docker compose -f docker-compose.prod.yml --env-file .env exec -T db pg_restore -U postgres -d sehat --clean --if-exists < /tmp/db.dump
docker compose -f docker-compose.prod.yml --env-file .env run --rm -T --no-deps app tar -C /app/data -xzf - < /tmp/photos.tar.gz
docker compose -f docker-compose.prod.yml --env-file .env start app && rm /tmp/db.dump /tmp/photos.tar.gz
```

Test a restore once before the pilot (on a copy of the server, or into a new database).

## 5. Logs and monitoring

* Logs: `docker compose -f docker-compose.prod.yml --env-file .env logs -f app` (also `caddy`, `db`); rotated at
  5 × 10 MB per container. Logs carry IDs and statuses, never photo text, names or tokens.
* Health: `https://<domain>/healthz` returns `{"status":"ok"}` (503 if the database is down). Point an uptime check
  (e.g. CloudWatch Synthetics or Route 53 health check) at it and alert by email.
* Watch: disk space (photos grow about 1-3 MB per prescription), the backup timer (`systemctl list-timers`), the
  certificate (Caddy renews by itself), Gemini spending in Google Cloud billing.

## 6. GitHub set-up (once, by a repository admin)

Workflow: `.github/workflows/sehat-rx.yml`. Add under Settings → Secrets and variables → Actions (no values in files):

| Name | Kind | Needed for |
|---|---|---|
| `AWS_REGION` | variable | `ap-south-1` |
| `AWS_DEPLOY_ROLE_ARN` | variable | IAM role GitHub assumes through OIDC; allows `ssm:SendCommand` on the instance and `ssm:GetCommandInvocation` |
| `EC2_INSTANCE_ID` | variable | the server, e.g. `i-0abc…` (the SSM agent must run on it; Ubuntu AMIs have it) |
| `APP_DOMAIN` | variable | the domain, for the final health check |
| `DEPLOY_DIR`, `DEPLOY_USER` | variables (optional) | default `/opt/sehat/deploy`, `ubuntu` |
| `REGISTRY` | variable (optional) | `ecr` to use Amazon ECR instead of GHCR; then also `ECR_REPOSITORY`, `AWS_BUILD_ROLE_ARN` |
| `DEPLOY_METHOD` | variable (optional) | `ssh` to deploy over SSH instead of SSM; then `EC2_HOST` (variable) and `EC2_SSH_KEY` (secret) |

Also: create the `production` environment with **required reviewers** (the deploy job waits for one of them), and in
AWS add GitHub's OIDC provider (`token.actions.githubusercontent.com`) with a role trust limited to this repository and
branch.

## 7. Questions for DevOps

1. Instance type and CPU (ARM `t4g` / `m7g` or Intel/AMD `t3` / `m6i`), memory, disk size, OS and version. (The image is
   built for both CPU types.)
2. Is there an Elastic IP, and who adds the DNS A record for the domain?
3. Security group: only 80 and 443 open to the internet? SSH closed (SSM Session Manager) or limited to office IPs?
4. Is the SSM agent running and does the instance role include `AmazonSSMManagedInstanceCore`?
5. Can GitHub Actions use OIDC to assume a deploy role (`ssm:SendCommand` on this instance only)? If not, SSH with a
   dedicated key.
6. Registry: GHCR (needs a read-only token on the server; the client org may restrict packages) or ECR (instance role
   pulls, no token)?
7. S3 bucket and KMS key for backups, with the instance role allowed to write; lifecycle 30 days; who can read them.
8. Where secrets live: Secrets Manager or SSM Parameter Store paths for `GEMINI_API_KEY`, `ADMIN_TOKEN`,
   `POSTGRES_PASSWORD`.
9. Uptime alert: CloudWatch / Route 53 health check on `/healthz`, alert to whom?
10. EBS snapshots of the server disk (daily, via AWS Backup) in addition to the database backup?
