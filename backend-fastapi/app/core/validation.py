"""Request-body validation compatible with NestJS ValidationPipe({whitelist: true, transform: true}) + class-validator.

Why not plain Pydantic errors: the old API returns class-validator's exact messages in `error.detail.message`, e.g.
    ["pin must match /^\\d{4}$/ regular expression", "pin must be a string"]
and clients and the parity check see them. So each DTO is declared here with the same decorators, in the same
source order, and the messages are produced the way class-validator does:

* properties of the class itself first, then inherited ones;
* for each property, constraints in REVERSE source order (TypeScript applies decorators bottom-up);
* @IsOptional skips every other check when the value is null or undefined;
* a missing required property fails every constraint (one message each);
* unknown properties are silently dropped (whitelist: true);
* @Type(() => Number) converts with JavaScript Number() before validation (transform: true).

Port a DTO by copying its decorators top to bottom into `Field(rules=[...])`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import bad_request

MISSING: Any = object()


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _is_number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


@dataclass(frozen=True)
class Rule:
    name: str
    check: Callable[[Any], bool]
    message: str  # "$property ..." template


def IsString() -> Rule:  # noqa: N802 - named after the class-validator decorator
    return Rule("isString", lambda v: isinstance(v, str), "$property must be a string")


def IsBoolean() -> Rule:  # noqa: N802
    return Rule("isBoolean", lambda v: isinstance(v, bool), "$property must be a boolean value")


def IsInt() -> Rule:  # noqa: N802
    return Rule(
        "isInt",
        lambda v: _is_number(v) and math.isfinite(v) and float(v).is_integer(),
        "$property must be an integer number",
    )


def IsNumber() -> Rule:  # noqa: N802
    return Rule(
        "isNumber",
        lambda v: _is_number(v) and math.isfinite(v),
        "$property must be a number conforming to the specified constraints",
    )


def IsArray() -> Rule:  # noqa: N802
    return Rule("isArray", lambda v: isinstance(v, list), "$property must be an array")


def IsNotEmpty() -> Rule:  # noqa: N802
    return Rule("isNotEmpty", lambda v: v not in ("", None, MISSING), "$property should not be empty")


def MinLength(n: int) -> Rule:  # noqa: N802
    return Rule(
        "minLength",
        lambda v: isinstance(v, str) and _utf16_len(v) >= n,
        f"$property must be longer than or equal to {n} characters",
    )


def MaxLength(n: int) -> Rule:  # noqa: N802
    return Rule(
        "maxLength",
        lambda v: isinstance(v, str) and _utf16_len(v) <= n,
        f"$property must be shorter than or equal to {n} characters",
    )


def Min(n: float) -> Rule:  # noqa: N802
    return Rule(
        "min", lambda v: _is_number(v) and not math.isnan(v) and v >= n, f"$property must not be less than {_fmt(n)}"
    )


def Max(n: float) -> Rule:  # noqa: N802
    return Rule(
        "max", lambda v: _is_number(v) and not math.isnan(v) and v <= n, f"$property must not be greater than {_fmt(n)}"
    )


def Matches(js_regex: str, flags: str = "") -> Rule:  # noqa: N802
    """js_regex is the pattern exactly as written between the slashes in the TS source."""
    # JavaScript semantics: \d and \w are ASCII-only, and `$` does not match before a trailing newline.
    py_flags = re.ASCII | (re.IGNORECASE if "i" in flags else 0)
    py_pattern = js_regex[:-1] + r"\Z" if js_regex.endswith("$") and not js_regex.endswith("\\$") else js_regex
    rx = re.compile(py_pattern, py_flags)
    return Rule(
        "matches",
        lambda v: isinstance(v, str) and rx.search(v) is not None,
        f"$property must match /{js_regex}/{flags} regular expression",
    )


def IsIn(values: list[Any]) -> Rule:  # noqa: N802
    def same(v: Any, x: Any) -> bool:  # Array.prototype.includes: strict equality, 1 === 1.0
        return (
            isinstance(v, bool) == isinstance(x, bool)
            and isinstance(v, str) == isinstance(x, str)
            and v is not MISSING
            and v == x
        )

    return Rule(
        "isIn",
        lambda v: any(same(v, x) for x in values),
        "$property must be one of the following values: " + ", ".join(str(x) for x in values),
    )


# validator.js 13.15 isUUID(str) with no version ("all"): versions 1-8 with an RFC variant, plus the nil and max UUIDs.
_UUID_RX = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
    r"|00000000-0000-0000-0000-000000000000|ffffffff-ffff-ffff-ffff-ffffffffffff)\Z",
    re.IGNORECASE,
)


def IsUUID() -> Rule:  # noqa: N802
    return Rule("isUuid", lambda v: isinstance(v, str) and _UUID_RX.match(v) is not None, "$property must be a UUID")


def ArrayMaxSize(n: int) -> Rule:  # noqa: N802
    return Rule(
        "arrayMaxSize",
        lambda v: isinstance(v, list) and len(v) <= n,
        f"$property must contain no more than {n} elements",
    )


def Each(rule: Rule) -> Rule:  # noqa: N802
    """{ each: true }: an array (or set) is checked item by item; any other value is checked as itself."""

    def check(v: Any) -> bool:
        return all(rule.check(x) for x in v) if isinstance(v, list) else rule.check(v)

    return Rule(rule.name, check, "each value in " + rule.message)


def _fmt(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else str(n)


@dataclass
class Field:
    name: str
    rules: list[Rule] = field(default_factory=list)  # in TS source order, top to bottom
    optional: bool = False
    to_number: bool = False  # @Type(() => Number)
    nested: Dto | None = None  # @ValidateNested() @Type(() => Nested)
    nested_each: bool = False  # property is an array of nested DTOs


@dataclass
class Dto:
    name: str
    fields: list[Field]
    parent: Dto | None = None

    def all_fields(self) -> list[Field]:
        own = {f.name for f in self.fields}
        inherited = [f for f in (self.parent.all_fields() if self.parent else []) if f.name not in own]
        return [*self.fields, *inherited]


def js_number(value: Any) -> Any:
    """class-transformer @Type(() => Number) on one value."""
    if value is None or value is MISSING:
        return value
    if isinstance(value, bool):
        return 1 if value else 0
    if _is_number(value):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return 0
        try:
            n = float(int(text, 0)) if text.lower().startswith(("0x", "0o", "0b")) else float(text)
        except ValueError:
            return math.nan
        if text.lower() in ("inf", "+inf", "-inf", "nan", "infinity", "+infinity", "-infinity") and text not in (
            "Infinity",
            "+Infinity",
            "-Infinity",
        ):
            return math.nan
        return int(n) if n.is_integer() else n
    return math.nan


def _validate(dto: Dto, body: Any, path: str, out: list[str]) -> dict[str, Any]:
    data = body if isinstance(body, dict) else {}
    clean: dict[str, Any] = {}
    for f in dto.all_fields():
        value = data.get(f.name, MISSING)
        if f.to_number:
            value = js_number(value)
        prop = f"{path}{f.name}"
        if f.optional and (value is MISSING or value is None):
            if value is None:
                clean[f.name] = None
            continue
        check_value = None if value is MISSING else value
        for rule in reversed(f.rules):
            if not rule.check(check_value):
                out.append(rule.message.replace("$property", prop))
        if f.nested is not None and value is not MISSING:
            if f.nested_each:
                if isinstance(value, list):
                    items = []
                    for i, item in enumerate(value):
                        if isinstance(item, dict):
                            items.append(_validate(f.nested, item, f"{prop}.{i}.", out))
                        else:
                            out.append(f"each value in nested property {prop} must be either object or array")
                            items.append(item)
                    value = items
                elif isinstance(value, dict):
                    value = _validate(f.nested, value, f"{prop}.", out)
                elif value is not None:
                    out.append(f"each value in nested property {prop} must be either object or array")
            elif isinstance(value, dict):
                value = _validate(f.nested, value, f"{prop}.", out)
            elif value is not None:
                out.append(f"nested property {prop} must be either object or array")
        if value is not MISSING:
            clean[f.name] = value
    # class-transformer copies the request's own keys in request order; whitelisting then drops unknown ones.
    return {k: clean[k] for k in data if k in clean}


def validate_body(dto: Dto, body: Any) -> dict[str, Any]:
    """Returns the whitelisted, transformed body, or raises the same 400 as ValidationPipe."""
    messages: list[str] = []
    clean = _validate(dto, body, "", messages)
    if messages:
        raise bad_request(messages)
    return clean
