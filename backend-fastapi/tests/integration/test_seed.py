"""Seed tools (app.seed) on a scratch database built by Alembic. Never touches vda_health.

Byte-for-byte equality with the NestJS seed scripts was checked side by side when they were ported; these tests keep
the behaviour: the data file is the NestJS one, the dev seed is idempotent, the IPHS seed inserts 3 documents with
928 chunks and 928 embeddings, verifies them, and refuses to insert twice.
"""

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest

from tests.integration.test_alembic_baseline import HOST, PASSWORD, PORT, USER, _alembic, _connect

ROOT = Path(__file__).resolve().parents[2]
SCRATCH_DB = "vda_seed_test"
TENANT = "11111111-2222-4333-8444-555555555555"


def _seed(module: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    run_env = {k: v for k, v in os.environ.items() if not k.startswith(("DB_", "IPHS_", "MOBILE_AUTH_"))}
    run_env.update(
        PYTHONPATH=str(ROOT),
        DB_HOST=HOST,
        DB_PORT=str(PORT),
        DB_USERNAME=USER,
        DB_PASSWORD=PASSWORD,
        DB_DATABASE=SCRATCH_DB,
        **env,
    )
    # cwd without a .env, so only the variables above count
    return subprocess.run(
        [sys.executable, "-m", f"app.seed.{module}", *args], cwd="/", env=run_env, capture_output=True, text=True
    )


@pytest.fixture
async def scratch_db() -> AsyncIterator[asyncpg.Connection]:
    try:
        admin = await _connect("postgres")
    except (OSError, asyncpg.PostgresError):
        pytest.skip("parity database server not reachable (run parity/reset_env.sh)")
    await admin.execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"')
    await admin.execute(f'CREATE DATABASE "{SCRATCH_DB}"')
    conn = None
    try:
        assert _alembic(SCRATCH_DB, "upgrade", "head").returncode == 0
        conn = await _connect(SCRATCH_DB)
        yield conn
    finally:
        if conn is not None:
            await conn.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)')
        await admin.close()


def test_data_file_is_the_nestjs_one() -> None:
    from app.seed import iphs

    data = iphs.load_data()  # checks the SHA-256 of the NestJS file and every record
    assert (len(data["documents"]), len(data["chunks"]), len(data["embeddings"])) == (3, 928, 928)


async def test_dev_tenant_seed_creates_once(scratch_db: asyncpg.Connection) -> None:
    first = _seed("dev_tenant")
    assert first.returncode == 0, first.stderr
    assert "Seeding development Tenant..." in first.stdout
    assert "Clinician user created with ID:" in first.stdout
    second = _seed("dev_tenant")
    assert "Tenant already exists with ID:" in second.stdout
    assert "Clinician user already exists with ID:" in second.stdout

    tenants = await scratch_db.fetch("SELECT name, domain, status FROM tenants")
    users = await scratch_db.fetch('SELECT "externalId", email, role, status FROM users')
    assert [tuple(t) for t in tenants] == [("VDA Dev Tenant", "dev.vdahealth.in", "ACTIVE")]
    assert [tuple(u) for u in users] == [("host-clinician-001", "clinician@vdahealth.in", "CLINICIAN", "ACTIVE")]


async def test_iphs_seed_apply_verify_and_refuse_twice(scratch_db: asyncpg.Connection) -> None:
    await scratch_db.execute(
        "INSERT INTO tenants (id, name, domain, status) VALUES ($1, 'Seed Test', 'seed.test', 'ACTIVE')", TENANT
    )
    check = _seed("iphs", "check", IPHS_SEED_TENANT_ID=TENANT)
    assert check.returncode == 0, check.stderr
    assert json.loads(check.stdout)["readyToApply"] is True

    apply = _seed("iphs", "apply", IPHS_SEED_TENANT_ID=TENANT)
    assert apply.returncode == 0, apply.stderr
    assert [d["chunks"] for d in json.loads(apply.stdout)["seeded"]] == [295, 451, 182]
    counts = await scratch_db.fetchrow(
        "SELECT (SELECT count(*) FROM knowledge_documents WHERE status = 'ACTIVE') AS docs,"
        " (SELECT count(*) FROM knowledge_chunks) AS chunks, (SELECT count(*) FROM knowledge_embeddings) AS embeddings"
    )
    assert tuple(counts) == (3, 928, 928)

    verify = _seed("iphs", "verify", IPHS_SEED_TENANT_ID=TENANT)
    assert verify.returncode == 0, verify.stderr
    assert json.loads(verify.stdout)["allThreeActiveAndEmbedded"] is True

    again = _seed("iphs", "apply", IPHS_SEED_TENANT_ID=TENANT)
    assert again.returncode == 1
    assert again.stderr.startswith("IPHS seed stopped: Destination conflicts; no records were inserted.")
    assert await scratch_db.fetchval("SELECT count(*) FROM knowledge_chunks") == 928


async def test_iphs_seed_refuses_a_tenant_other_than_the_mobile_one(scratch_db: asyncpg.Connection) -> None:
    result = _seed(
        "iphs", "check", IPHS_SEED_TENANT_ID=TENANT, MOBILE_AUTH_TENANT_ID="22222222-2222-4333-8444-555555555555"
    )
    assert result.returncode == 1
    assert result.stderr.strip() == "IPHS seed stopped: IPHS_SEED_TENANT_ID differs from MOBILE_AUTH_TENANT_ID."
