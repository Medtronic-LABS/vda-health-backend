"""JavaScript value semantics for the loosely typed record payloads the old services pass around
(`unknown` / `Record<string, unknown>` in TS): property access, truthiness, `||`, `.length`, for-of."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.core.jsjson import UNDEFINED


def is_nullish(value: Any) -> bool:
    """value == null (null or undefined)."""
    return value is None or value is UNDEFINED


def truthy(value: Any) -> bool:
    """JS truthiness: objects and arrays are truthy even when empty; 0, NaN, "", null, undefined are not."""
    if is_nullish(value) or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, int | float):
        return value == value and value != 0
    if isinstance(value, str):
        return value != ""
    return True


def js_or(*values: Any) -> Any:
    """a || b || c: the first truthy operand, else the last one."""
    for v in values[:-1]:
        if truthy(v):
            return v
    return values[-1]


def prop(obj: Any, key: str) -> Any:
    """obj[key] on a JSON-shaped value. Missing keys are `undefined`; reading from null/undefined throws TypeError.
    Strings, arrays, numbers and booleans have none of the named properties the ported code reads."""
    if obj is None or obj is UNDEFINED:
        kind = "null" if obj is None else "undefined"
        raise TypeError(f"Cannot read properties of {kind} (reading '{key}')")
    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED)
    return UNDEFINED


def js_length(value: Any) -> Any:
    """value.length (UTF-16 code units for strings; a plain object's own `length` property; else undefined)."""
    if isinstance(value, list):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-16-le")) // 2
    return prop(value, "length")


def object_keys_length(value: Any) -> int:
    """Object.keys(value).length (value is not null/undefined here)."""
    if isinstance(value, dict | list):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-16-le")) // 2
    return 0


def iterate(value: Any) -> Iterable[Any]:
    """for (const x of value): arrays and strings (by code point) iterate; anything else throws TypeError."""
    if isinstance(value, list | str):
        return value
    raise TypeError("object is not iterable")
