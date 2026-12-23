"""Database connection for the seed tools: the DB_* variables, as the NestJS seed scripts read them."""

from __future__ import annotations

import os
from typing import Any

import asyncpg
from dotenv import dotenv_values

from app.core.db import ssl_for


def environment() -> dict[str, str]:
    """process.env after dotenv.config(): `.env` fills in, real environment variables win."""
    file_values = {k: v for k, v in dotenv_values(".env").items() if v is not None}
    return {**file_values, **os.environ}


async def connect(password_default: str | None) -> asyncpg.Connection:
    env = environment()
    params: dict[str, Any] = {
        "host": env.get("DB_HOST") or "localhost",
        "port": int(env.get("DB_PORT") or "5432"),
        "user": env.get("DB_USERNAME") or "postgres",
        "password": env.get("DB_PASSWORD") or password_default,
        "database": env.get("DB_DATABASE") or "vda_health",
        "ssl": ssl_for(env.get("DATABASE_SSL") == "true"),
    }
    return await asyncpg.connect(**params)
