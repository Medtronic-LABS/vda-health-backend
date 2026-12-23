"""Async SQLAlchemy engine on the EXISTING PostgreSQL schema (no migrations run from Python; see alembic/)."""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import String, Text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from app.core.config import Settings


class Base(DeclarativeBase):
    """Models map existing tables and their camelCase column names exactly (e.g. Column("tenantId", ...))."""


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def ssl_option(settings: Settings) -> ssl.SSLContext | bool:
    """TypeORM `ssl`: DATABASE_SSL=true -> encrypted, certificate not verified ({rejectUnauthorized: false});
    otherwise no SSL at all (`ssl: false`)."""
    return ssl_for(settings.database_ssl)


def ssl_for(enabled: bool) -> ssl.SSLContext | bool:
    """The connection `ssl` value for DATABASE_SSL on (True) or off (False)."""
    if not enabled:
        return False
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def init_engine(settings: Settings) -> AsyncEngine:
    global _engine, _sessionmaker
    url = (
        f"postgresql+asyncpg://{settings.db_username}:{settings.db_password}"
        f"@{settings.db_host}:{settings.db_port}/{settings.db_database}"
    )
    _engine = create_async_engine(
        url,
        pool_size=settings.db_pool_size,  # TypeORM extra.max = DB_POOL_SIZE
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"timeout": settings.db_connection_timeout_ms / 1000, "ssl": ssl_option(settings)},
    )
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


async def dispose_engine() -> None:
    if _engine is not None:
        await _engine.dispose()


def engine() -> AsyncEngine:
    assert _engine is not None, "database engine not initialised"
    return _engine


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    assert _sessionmaker is not None, "database engine not initialised"
    return _sessionmaker


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, committed by the service code that writes."""
    async with sessionmaker()() as session:
        yield session


def row_json(obj: Any) -> dict[str, Any]:
    """A mapped row as TypeORM serialises an entity: every column under its database name, uuids as strings,
    decimals as strings (node-postgres), dates as 'YYYY-MM-DD', timestamps as toISOString()."""
    import datetime as _dt
    import uuid as _uuid
    from decimal import Decimal

    from sqlalchemy import inspect as _inspect

    from app.core.jsjson import js_iso

    out: dict[str, Any] = {}
    for attr in _inspect(obj).mapper.column_attrs:
        value = getattr(obj, attr.key)
        if isinstance(value, _uuid.UUID):
            value = str(value)
        elif isinstance(value, _dt.datetime):
            value = js_iso(value)
        elif isinstance(value, _dt.date):
            value = value.isoformat()
        elif isinstance(value, Decimal):
            value = str(value)
        out[attr.columns[0].name] = value
    return out


# ---- node-postgres parameter conversion for text columns ---------------------------------------------------------
# The old backend binds every parameter through node-postgres `prepareValue` (pg 8.23, lib/utils.js): a non-string
# value bound to a text column is converted, never rejected. Arrays become a Postgres array literal ('{NULL,"a"}'),
# objects become JSON text, numbers and booleans their JS string form. asyncpg instead refuses non-str values for
# text parameters (500). These types reproduce the old conversion for every String/Text column.


def _pg_escape_element(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _pg_array_string(items: list[Any]) -> str:
    parts = []
    for item in items:
        if item is None or _is_undefined(item):
            parts.append("NULL")
        elif isinstance(item, list):
            parts.append(_pg_array_string(item))
        elif isinstance(item, bytes | bytearray):
            parts.append("\\\\x" + bytes(item).hex())
        else:
            parts.append(_pg_escape_element(str(node_pg_value(item))))
    return "{" + ",".join(parts) + "}"


def _is_undefined(value: Any) -> bool:
    from app.core.jsjson import UNDEFINED

    return value is UNDEFINED


def node_pg_value(value: Any) -> Any:
    """prepareValue(val) for a value bound as text."""
    if value is None or _is_undefined(value) or isinstance(value, str | bytes | bytearray):
        return None if _is_undefined(value) else value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        from app.core.jstext import js_str

        return js_str(value)
    if isinstance(value, list):
        return _pg_array_string(value)
    if isinstance(value, dict):
        from app.core.jsjson import js_stringify

        return js_stringify(value)
    return value


class NodeString(TypeDecorator[Any]):
    """String column bound like node-postgres (see node_pg_value)."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return node_pg_value(value)


class NodeText(TypeDecorator[Any]):
    """Text column bound like node-postgres (see node_pg_value)."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return node_pg_value(value)
