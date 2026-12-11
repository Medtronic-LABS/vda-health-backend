"""Alembic environment (async). Reads the same DB_* settings as the app."""

import asyncio

from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.core.config import get_settings
from app.core.db import Base
from app.modules.auth import models  # noqa: F401 - register tables for autogenerate comparisons

target_metadata = Base.metadata


def _url() -> str:
    s = get_settings()
    return f"postgresql+asyncpg://{s.db_username}:{s.db_password}@{s.db_host}:{s.db_port}/{s.db_database}"


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as conn:
        await conn.run_sync(
            lambda c: (context.configure(connection=c, target_metadata=target_metadata), context.run_migrations())
        )
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
