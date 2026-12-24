"""Small helpers for the module's SQL (plain SQL through SQLAlchemy's text(), on the backend's async sessions)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def js(value: Any) -> str:
    """A value for a JSONB parameter (write it as CAST(:p AS JSONB) in the SQL)."""
    return json.dumps(value, ensure_ascii=False)


def plain(value: Any) -> Any:
    """Dates as ISO strings, everything else unchanged (for JSON responses)."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


async def rows(db: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    result = await db.execute(text(sql), dict(params or {}))
    return [{k: plain(v) for k, v in r.items()} for r in result.mappings().all()]


async def one(db: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    found = await rows(db, sql, params)
    return found[0] if found else None


async def value(db: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> Any:
    result = await db.execute(text(sql), dict(params or {}))
    return result.scalar()


async def run(db: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> int:
    """Run a statement; returns the number of rows changed."""
    result = await db.execute(text(sql), dict(params or {}))
    return int(getattr(result, "rowcount", 0) or 0)


async def event(
    db: AsyncSession, actor: str, entity: str, entity_id: Any, action: str, details: dict[str, Any] | None = None
) -> None:
    await db.execute(
        text(
            "INSERT INTO rx_events (actor, entity, entity_id, action, details)"
            " VALUES (:actor, :entity, :eid, :action, CAST(:details AS JSONB))"
        ),
        {"actor": actor, "entity": entity, "eid": str(entity_id), "action": action, "details": js(details or {})},
    )
