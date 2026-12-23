"""JavaScript-compatible JSON and date helpers.

The old backend serialises with JSON.stringify and Date.prototype.toISOString. Matching them byte for byte matters
in three places: response bodies (parity check 2), hashes of request bodies (idempotency keys shared in Redis with
the old backend during QA), and timestamps (always UTC, millisecond precision, trailing "Z").
"""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from starlette.responses import JSONResponse


def js_iso(dt: datetime | None) -> str | None:
    """Date.prototype.toISOString(): UTC, milliseconds (truncated, as node-postgres parses them), 'Z'."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        # TypeORM reads `timestamp without time zone` as the Node process's LOCAL time (IST on the dev machines,
        # UTC in containers). astimezone() on a naive value does the same with this process's local time.
        dt = dt.astimezone()
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _js_number(n: float | int) -> str:
    if isinstance(n, bool):
        return "true" if n else "false"
    if isinstance(n, int):
        return str(n)
    if math.isnan(n) or math.isinf(n):
        return "null"
    if n == 0:
        return "0"
    if n < 0:
        return "-" + _js_number(-n)
    # Number::toString per ECMA-262: shortest round-trip digits (Python repr gives the same digits), fixed notation
    # for 1e-7 <= |n| < 1e21. Python's repr switches to exponent form at 1e-5 and 1e16, so it cannot be used as is.
    t = Decimal(repr(n)).normalize().as_tuple()
    digits = "".join(map(str, t.digits))
    k = len(digits)
    e10 = k + int(t.exponent)
    if k <= e10 <= 21:
        return digits + "0" * (e10 - k)
    if 0 < e10 <= 21:
        return digits[:e10] + "." + digits[e10:]
    if -6 < e10 <= 0:
        return "0." + "0" * (-e10) + digits
    exp = e10 - 1
    return digits[0] + ("." + digits[1:] if k > 1 else "") + "e" + ("+" if exp >= 0 else "-") + str(abs(exp))


def to_jsonable(value: Any) -> Any:
    """What JSON.stringify would see after Date.toJSON / undefined-dropping."""
    if value is _INVALID_DATE:
        return None  # Invalid Date.toJSON() is null
    if isinstance(value, datetime):
        return js_iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)  # node-postgres returns numeric/decimal columns as strings
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items() if v is not _UNDEFINED}
    if isinstance(value, list | tuple):
        return [None if v is _UNDEFINED else to_jsonable(v) for v in value]
    return value


class _Undefined:
    """Marks a key JSON.stringify would drop (a property set to undefined)."""

    def __repr__(self) -> str:
        return "undefined"

    def __bool__(self) -> bool:  # undefined is falsy
        return False


_UNDEFINED = _Undefined()
UNDEFINED: Any = _UNDEFINED


class _InvalidDate:
    """A JavaScript `Invalid Date`: still `instanceof Date` and truthy, every comparison with it is false,
    toISOString() throws RangeError, JSON.stringify writes null."""

    def __repr__(self) -> str:
        return "Invalid Date"


_INVALID_DATE = _InvalidDate()
INVALID_DATE: Any = _INVALID_DATE
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_TIME_MS = 8.64e15


def js_is_date(value: Any) -> bool:
    """value instanceof Date (aware datetimes and INVALID_DATE stand for JS Dates)."""
    return isinstance(value, datetime) or value is _INVALID_DATE


def js_date_from_ms(ms: float) -> Any:
    """new Date(number): TimeClip (NaN / out of range -> Invalid Date, fractions truncated toward zero)."""
    if math.isnan(ms) or math.isinf(ms) or abs(ms) > _MAX_TIME_MS:
        return _INVALID_DATE
    try:
        return _EPOCH + timedelta(milliseconds=int(ms))
    except OverflowError:  # beyond Python's year 9999; JS still has a date there
        raise ValueError("date outside the supported range") from None


def js_new_date(value: Any) -> Any:
    """new Date(value) for one JSON-shaped argument. Returns an aware UTC datetime or INVALID_DATE."""
    if js_is_date(value):
        return value
    if isinstance(value, list):
        from app.core.jstext import js_str

        value = js_str(value)  # ToPrimitive: Array.prototype.toString
    elif isinstance(value, dict):
        return _INVALID_DATE  # "[object Object]"
    if value is None:
        return js_date_from_ms(0)
    if value is _UNDEFINED:
        return _INVALID_DATE
    if isinstance(value, bool):
        return js_date_from_ms(1 if value else 0)
    if isinstance(value, int | float):
        return js_date_from_ms(value)
    if isinstance(value, str):
        parsed = js_parse_date(value)
        return _INVALID_DATE if parsed is None else parsed
    return _INVALID_DATE


def js_date_ge(a: Any, b: Any) -> bool:
    """a >= b for two JS Dates (false when either is an Invalid Date)."""
    if a is _INVALID_DATE or b is _INVALID_DATE:
        return False
    return bool(a >= b)


def js_date_lt(a: Any, b: Any) -> bool:
    if a is _INVALID_DATE or b is _INVALID_DATE:
        return False
    return bool(a < b)


def js_to_iso(value: Any) -> str:
    """Date.prototype.toISOString() that throws RangeError (ValueError here) on an Invalid Date."""
    if value is _INVALID_DATE:
        raise ValueError("Invalid time value")
    out = js_iso(value)
    assert out is not None
    return out


def js_stringify(value: Any, indent: int | None = None) -> str:
    """JSON.stringify(value), or JSON.stringify(value, null, indent) when `indent` is given (empty objects and
    arrays stay "{}" / "[]", members go on their own lines, keys are followed by ": ")."""
    step = " " * min(indent, 10) if indent else ""

    def enc(v: Any, pad: str) -> str:
        if v is None:
            return "null"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, int | float):
            return _js_number(v)
        if isinstance(v, str):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, dict):
            if not step:
                return (
                    "{"
                    + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{enc(x, pad)}" for k, x in v.items())
                    + "}"
                )
            if not v:
                return "{}"
            inner = pad + step
            body = f",\n{inner}".join(
                f"{json.dumps(str(k), ensure_ascii=False)}: {enc(x, inner)}" for k, x in v.items()
            )
            return "{\n" + inner + body + "\n" + pad + "}"
        if isinstance(v, list | tuple):
            if not step:
                return "[" + ",".join(enc(x, pad) for x in v) + "]"
            if not v:
                return "[]"
            inner = pad + step
            return "[\n" + inner + f",\n{inner}".join(enc(x, inner) for x in v) + "\n" + pad + "]"
        return enc(to_jsonable(v), pad)

    return enc(to_jsonable(value), "")


class JSONResponseJS(JSONResponse):
    """application/json; charset=utf-8 body produced like Express res.json()."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return js_stringify(content).encode("utf-8")

    def init_headers(self, headers: Any = None) -> None:
        super().init_headers(headers)
        self.raw_headers = [(k, v) for k, v in self.raw_headers if k != b"content-type"]
        self.raw_headers.append((b"content-type", b"application/json; charset=utf-8"))


_ISO_DATE = re.compile(
    r"^([+-]\d{6}|\d{4})(?:-(\d{2})(?:-(\d{2}))?)?"
    r"(?:T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})?)?$"
)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def js_parse_date(value: str) -> datetime | None:
    """new Date(string): the ISO forms exactly (date-only = UTC, date-time without offset = local time), plus the
    common legacy forms V8 also accepts (M/D/YYYY, 'Mon D, YYYY', 'D Mon YYYY', local time). None = Invalid Date."""
    text = value.strip()
    m = _ISO_DATE.match(text)
    try:
        if m:
            year, month, day = int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)
            if not 1 <= day <= 31:
                return None
            # V8 accepts any day up to 31 and rolls over ("2026-02-30" is 2 March).
            rolled = datetime(year, month, 1) + timedelta(days=day - 1)
            if m.group(4) is None:
                return rolled.replace(tzinfo=UTC)
            hh, mi, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
            ms = int((m.group(7) or "0")[:3].ljust(3, "0"))
            naive = rolled.replace(hour=hh, minute=mi, second=ss, microsecond=ms * 1000)
            offset = m.group(8)
            if offset is None:
                return naive.astimezone().astimezone(UTC)
            if offset == "Z":
                return naive.replace(tzinfo=UTC)
            sign = 1 if offset[0] == "+" else -1
            delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6]))
            return (naive - sign * delta).replace(tzinfo=UTC)
        legacy = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
        if legacy:
            return (
                datetime(int(legacy.group(3)), int(legacy.group(1)), int(legacy.group(2))).astimezone().astimezone(UTC)
            )
        words = re.match(r"^([A-Za-z]{3,})\.?\s+(\d{1,2}),?\s+(\d{4})$", text) or None
        if words and words.group(1)[:3].lower() in _MONTHS:
            month = _MONTHS.index(words.group(1)[:3].lower()) + 1
            return datetime(int(words.group(3)), month, int(words.group(2))).astimezone().astimezone(UTC)
        words = re.match(r"^(\d{1,2})\s+([A-Za-z]{3,})\.?,?\s+(\d{4})$", text)
        if words and words.group(2)[:3].lower() in _MONTHS:
            month = _MONTHS.index(words.group(2)[:3].lower()) + 1
            return datetime(int(words.group(3)), month, int(words.group(1))).astimezone().astimezone(UTC)
    except ValueError:
        return None
    return None


def to_local_naive(dt: datetime) -> datetime:
    """How TypeORM writes a Date into a `timestamp without time zone` column: the process's local wall time."""
    return dt.astimezone().replace(tzinfo=None)
