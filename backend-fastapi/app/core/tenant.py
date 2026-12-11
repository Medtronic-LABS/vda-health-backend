"""Tenant scoping helpers, ported from src/tenants/tenant-isolation.utils.ts (unused by routes in the old code too;
kept with its tests so the behaviour is available when queries are built from options dictionaries)."""

from __future__ import annotations

from typing import Any


def enforce_tenant(tenant_id: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """enforceTenantFindOne / enforceTenantFindMany: add tenantId to every where-condition."""
    options = dict(options or {})
    where = options.get("where") or {}
    options["where"] = (
        [{**c, "tenantId": tenant_id} for c in where] if isinstance(where, list) else {**where, "tenantId": tenant_id}
    )
    return options
