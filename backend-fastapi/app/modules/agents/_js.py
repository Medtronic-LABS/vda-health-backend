"""Small JavaScript-semantics helpers shared by the agent ports (property access, truthiness, String(), join)."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from app.core.jsjson import UNDEFINED
from app.core.jstext import js_str


def js_truthy(value: Any) -> bool:
    """Boolean(value): undefined, null, false, 0, NaN and '' are falsy; objects and arrays are truthy."""
    if value is None or value is UNDEFINED or value is False:
        return False
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value != 0 and not math.isnan(value)
    if isinstance(value, str):
        return value != ""
    return True


def js_or(a: Any, b: Any) -> Any:
    """a || b"""
    return a if js_truthy(a) else b


def prop(obj: Any, key: str) -> Any:
    """obj.key: TypeError on null/undefined, undefined for a missing key or a primitive without that property."""
    if obj is None or obj is UNDEFINED:
        raise TypeError(f"Cannot read properties of {js_template(obj)} (reading '{key}')")
    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED)
    if isinstance(obj, list | str) and key == "length":
        return len(obj) if isinstance(obj, list) else len(obj.encode("utf-16-le")) // 2
    return UNDEFINED


def opt_prop(obj: Any, key: str) -> Any:
    """obj?.key"""
    if obj is None or obj is UNDEFINED:
        return UNDEFINED
    return prop(obj, key)


def js_number_to_string(x: float) -> str:
    """Number::toString(x) per ECMA-262 (shortest round-trip digits; fixed notation for 1e-7 <= |x| < 1e21)."""
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    if x < 0:
        return "-" + js_number_to_string(-x)
    t = Decimal(repr(x)).normalize().as_tuple()  # repr gives the shortest round-trip digits, as JS does
    digits = "".join(map(str, t.digits))
    n = len(digits) + int(t.exponent)
    k = len(digits)
    if k <= n <= 21:
        return digits + "0" * (n - k)
    if 0 < n <= 21:
        return digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return "0." + "0" * (-n) + digits
    e = n - 1
    sign = "+" if e >= 0 else "-"
    return (digits[0] + ("." + digits[1:] if k > 1 else "")) + "e" + sign + str(abs(e))


def js_template(value: Any) -> str:
    """`${value}` (String(value)), including undefined."""
    if value is UNDEFINED:
        return "undefined"
    if isinstance(value, float):
        return js_number_to_string(value)
    if isinstance(value, list):
        return ",".join("" if v is None or v is UNDEFINED else js_template(v) for v in value)
    return js_str(value)


def js_join(values: list[Any], sep: str = ",") -> str:
    """Array.prototype.join: null and undefined become ''."""
    return sep.join("" if v is None or v is UNDEFINED else js_template(v) for v in values)


def js_array(value: Any, name: str) -> list[Any]:
    """value.map(...): only arrays have .map (TypeError otherwise)."""
    if not isinstance(value, list):
        raise TypeError(f"{name}.map is not a function")
    return value
