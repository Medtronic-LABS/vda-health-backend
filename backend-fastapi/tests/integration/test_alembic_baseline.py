"""The Alembic baseline builds the same schema the NestJS backend's migrations built.

Reference: database `vda_parity`, restored by `parity/reset_env.sh` from `golden/seed.dump` (a snapshot of a database
the NestJS backend migrated). A scratch database `vda_alembic_test` is created, migrated with `alembic upgrade head`,
compared with it catalog by catalog, and dropped. Never touches `vda_health`.
"""

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_DB = "vda_parity"
SCRATCH_DB = "vda_alembic_test"
HOST = os.environ.get("PARITY_DB_HOST", "localhost")
PORT = int(os.environ.get("PARITY_DB_PORT", "5433"))
USER = os.environ.get("PARITY_DB_USER", "postgres")
PASSWORD = os.environ.get("PARITY_DB_PASSWORD") or (dotenv_values(ROOT / ".env").get("DB_PASSWORD") or "")

SNAPSHOT_QUERIES = {
    "extensions": "SELECT extname FROM pg_extension ORDER BY 1",
    "columns": """
        SELECT table_name, column_name, data_type, udt_name, is_nullable, column_default,
               character_maximum_length, numeric_precision, numeric_scale
        FROM information_schema.columns WHERE table_schema = 'public' AND table_name <> 'alembic_version'
        ORDER BY 1, 2""",
    "constraints": """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND conrelid::regclass::text <> 'alembic_version'
        ORDER BY 1, 2""",
    "indexes": """
        SELECT tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version' ORDER BY 1, 2""",
    "types": """
        SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder) FROM pg_type t
        JOIN pg_enum e ON e.enumtypid = t.oid GROUP BY 1 ORDER BY 1""",
    "triggers": """
        SELECT event_object_table, trigger_name, action_statement FROM information_schema.triggers
        WHERE trigger_schema = 'public' ORDER BY 1, 2""",
    "functions": """
        SELECT p.proname, pg_get_function_identity_arguments(p.oid) FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e'
        WHERE n.nspname = 'public' AND d.objid IS NULL ORDER BY 1, 2""",
    "nestjs_migrations": 'SELECT "timestamp", "name" FROM "migrations" ORDER BY "id"',
}


async def _connect(database: str) -> asyncpg.Connection:
    return await asyncpg.connect(host=HOST, port=PORT, user=USER, password=PASSWORD, database=database)


async def _snapshot(database: str) -> dict[str, list[tuple[object, ...]]]:
    conn = await _connect(database)
    try:
        return {name: [tuple(r) for r in await conn.fetch(sql)] for name, sql in SNAPSHOT_QUERIES.items()}
    finally:
        await conn.close()


def _alembic(database: str, *args: str) -> subprocess.CompletedProcess[str]:
    # Only what a migration needs; the unit-test settings file override is dropped so nothing else leaks in.
    env = {k: v for k, v in os.environ.items() if k != "VDA_ENV_FILE"}
    env.update(
        VDA_ENV_FILE="/nonexistent",
        DB_HOST=HOST,
        DB_PORT=str(PORT),
        DB_USERNAME=USER,
        DB_PASSWORD=PASSWORD,
        DB_DATABASE=database,
        REDIS_HOST=env.get("REDIS_HOST", "localhost"),
        REDIS_PORT=env.get("REDIS_PORT", "6379"),
    )
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True)


@pytest.fixture
async def scratch_db() -> AsyncIterator[str]:
    try:
        admin = await _connect("postgres")
        await (await _connect(REFERENCE_DB)).close()
    except (OSError, asyncpg.PostgresError):
        pytest.skip("parity database not reachable (run parity/reset_env.sh)")
    await admin.execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"')
    await admin.execute(f'CREATE DATABASE "{SCRATCH_DB}"')
    try:
        yield SCRATCH_DB
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)')
        await admin.close()


async def test_empty_database_gets_the_nestjs_schema(scratch_db: str) -> None:
    result = _alembic(scratch_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr

    built, reference = await _snapshot(scratch_db), await _snapshot(REFERENCE_DB)
    assert len(built["nestjs_migrations"]) == 36
    for part in SNAPSHOT_QUERIES:
        assert built[part] == reference[part], f"{part} differs from the NestJS-migrated database"


async def test_running_again_changes_nothing(scratch_db: str) -> None:
    assert _alembic(scratch_db, "upgrade", "head").returncode == 0
    before = await _snapshot(scratch_db)
    conn = await _connect(scratch_db)
    try:
        await conn.execute("DROP TABLE alembic_version")  # make Alembic run the baseline again over a full schema
    finally:
        await conn.close()
    assert _alembic(scratch_db, "upgrade", "head").returncode == 0
    assert await _snapshot(scratch_db) == before


async def test_unknown_newer_nestjs_migration_stops_without_changes(scratch_db: str) -> None:
    assert _alembic(scratch_db, "upgrade", "head").returncode == 0
    conn = await _connect(scratch_db)
    try:
        await conn.execute("DROP TABLE alembic_version")
        await conn.execute(
            """INSERT INTO "migrations"("timestamp", "name") VALUES (1999999999999, 'Future1999999999999')"""
        )
        result = _alembic(scratch_db, "upgrade", "head")
        assert result.returncode != 0
        assert "does not know" in result.stderr
        assert await conn.fetchval("SELECT to_regclass('alembic_version')") is None
    finally:
        await conn.close()


async def test_downgrade_is_refused(scratch_db: str) -> None:
    assert _alembic(scratch_db, "upgrade", "head").returncode == 0
    result = _alembic(scratch_db, "downgrade", "base")
    assert result.returncode != 0
    conn = await _connect(scratch_db)
    try:
        assert await conn.fetchval('SELECT count(*) FROM "migrations"') == 36
    finally:
        await conn.close()
