"""String helpers with JavaScript regex/trim semantics (\\s, \\d and String.prototype.trim differ from Python's)."""

import re
from typing import Any

# ECMAScript WhiteSpace + LineTerminator: what \s matches and what trim() removes.
JS_WS = "\t\n\x0b\x0c\r    -     　﻿"
_WS_RUN = re.compile(f"[{JS_WS}]+")
_CONTROL = re.compile("[\u0000-\u001f\u007f]")


def js_trim(value: str) -> str:
    return re.sub(f"^[{JS_WS}]+|[{JS_WS}]+$", "", value)


def collapse_ws(value: str) -> str:
    """value.replace(/\\s+/g, ' ')"""
    return _WS_RUN.sub(" ", value)


def non_digits_removed(value: str) -> str:
    """value.replace(/\\D/g, '') — JavaScript \\d is ASCII 0-9 only."""
    return re.sub(r"[^0-9]", "", value)


def locale_key(value: str) -> tuple[tuple[tuple[int, int | str], ...], tuple[int, ...]]:
    """Sort key approximating String.prototype.localeCompare (ICU root collation, non-ignorable): primary order is
    whitespace < punctuation < symbols < digits < letters, letters compared case- and accent-insensitively; ties are
    broken lowercase-first. Enough for the facility and patient names the old code sorts."""
    import unicodedata

    primary: list[tuple[int, int | str]] = []
    tertiary: list[int] = []
    for ch in value:
        cat = unicodedata.category(ch)
        if ch.isspace():
            primary.append((0, 0))
        elif cat.startswith("P"):
            primary.append((1, ord(ch)))
        elif cat.startswith("S"):
            primary.append((2, ord(ch)))
        elif ch.isdigit():
            primary.append((3, int(unicodedata.digit(ch, 0))))
        elif ch.isalpha():
            base = unicodedata.normalize("NFD", ch)[0].casefold()
            primary.append((4, base))
        else:
            primary.append((5, ord(ch)))
        tertiary.append(1 if ch.isupper() else 0)
    return tuple(primary), tuple(tertiary)


def js_str(value: Any) -> str:
    """String(value) for JSON-shaped values (null -> "null", objects -> "[object Object]", arrays joined by ",")."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        from app.core.jsjson import _js_number

        return (
            _js_number(value)
            if value == value and abs(value) != float("inf")
            else ("NaN" if value != value else ("Infinity" if value > 0 else "-Infinity"))
        )
    if isinstance(value, list):
        return ",".join("" if v is None else js_str(v) for v in value)
    return "[object Object]"


def js_strict_equal(a: Any, b: Any) -> bool:
    """a === b for JSON-shaped values: objects and arrays are only equal to themselves."""
    if isinstance(a, dict | list) or isinstance(b, dict | list):
        return a is b
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    return type(a) is type(b) and a == b
