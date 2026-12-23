"""Baseline: the database schema the NestJS backend created (its 36 TypeORM migrations, commit bd54f35).

This does what the NestJS `migration:run` command did, so the same database works for both backends:

- Enables the `uuid-ossp` and `vector` extensions and creates TypeORM's `migrations` table if missing, as TypeORM did.
- Runs every NestJS migration that is not yet recorded in `migrations`, in timestamp order, and records it there.
  The SQL of each one is in `alembic/nestjs_schema/` (exactly what its `up()` ran).

So an empty database gets the full schema, a database NestJS already migrated is left unchanged, and a database a few
NestJS migrations behind gets only the missing ones. A database with a NestJS migration this list does not know is
newer than this backend: it stops with an error and changes nothing.

Revision ID: 0001_baseline
Revises:
"""

import re
from pathlib import Path

import sqlalchemy as sa

from alembic import op

revision = "0001_baseline"
down_revision = None

SQL_DIR = Path(__file__).resolve().parent.parent / "nestjs_schema"
STATEMENT_MARK = "-- @@ statement @@"

# What TypeORM ran itself before the migrations (postgres driver setup and its bookkeeping table).
TYPEORM_SETUP = [
    'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"',
    'CREATE EXTENSION IF NOT EXISTS "vector"',
]
TYPEORM_MIGRATIONS_TABLE = (
    'CREATE TABLE "migrations" ("id" SERIAL NOT NULL, "timestamp" bigint NOT NULL, '
    '"name" character varying NOT NULL, CONSTRAINT "PK_8c82d7f526340ab734260ea46be" PRIMARY KEY ("id"))'
)


def nestjs_migrations() -> list[tuple[int, str, list[str]]]:
    """(timestamp, TypeORM name, statements) for each NestJS migration, oldest first."""
    found = []
    for path in SQL_DIR.glob("*.sql"):
        stamp, cls = re.fullmatch(r"(\d+)-(\w+)\.sql", path.name).groups()  # type: ignore[union-attr]
        chunks = path.read_text(encoding="utf-8").split(STATEMENT_MARK)[1:]
        found.append((int(stamp), f"{cls}{stamp}", [c.strip() for c in chunks if c.strip()]))
    return sorted(found)


def _run_script(conn: sa.Connection, sql: str) -> None:
    """Run SQL as TypeORM did: the simple query protocol, so one string may hold several commands. Same transaction."""
    conn.connection.dbapi_connection.run_async(lambda raw: raw.execute(sql))  # type: ignore[union-attr]


def upgrade() -> None:
    conn = op.get_bind()
    for sql in TYPEORM_SETUP:
        conn.exec_driver_sql(sql)
    has_table = conn.execute(
        sa.text(
            "SELECT 1 FROM information_schema.tables"
            " WHERE table_schema = current_schema() AND table_name = 'migrations'"
        )
    ).first()
    if not has_table:
        conn.exec_driver_sql(TYPEORM_MIGRATIONS_TABLE)

    known = nestjs_migrations()
    applied = {row[0] for row in conn.execute(sa.text('SELECT "name" FROM "migrations"'))}
    unknown = sorted(applied - {name for _, name, _ in known})
    if unknown:
        raise RuntimeError(f"Database has NestJS migrations this backend does not know (newer schema?): {unknown}")

    for stamp, name, statements in known:
        if name in applied:
            continue
        for sql in statements:
            _run_script(conn, sql)
        conn.execute(sa.text('INSERT INTO "migrations"("timestamp", "name") VALUES (:t, :n)'), {"t": stamp, "n": name})


def downgrade() -> None:
    raise RuntimeError("The baseline schema cannot be downgraded: it would drop every table and its data.")
