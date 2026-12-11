"""JavaScript regular expressions in Python, for the many patterns the old code runs on patient text.

JS semantics reproduced (ES2018+, V8):
* `\\b`, `\\B`, `\\d`, `\\D`, `\\w`, `\\W` are ASCII-only (with or without the u flag);
* `\\s` / `\\S` are Unicode whitespace (the ECMAScript WhiteSpace + LineTerminator set), inside and outside classes;
* `.` matches anything except \\n \\r \\u2028 \\u2029 (no s flag); `$` / `^` mean end / start of input (no m flag);
* `\\p{...}` property escapes (u flag) are kept: the `regex` package understands them;
* flags: i (ASCII and simple Unicode case folding), g (ignored here: use findall/sub), u, s, m.

Usage: `js_re(r"\\b(?:stroke)\\b", "i").search(text)`; patterns are written exactly as in the TS source.
"""

from __future__ import annotations

import functools

import regex

from app.core.jstext import JS_WS

_WS_CLASS = "".join("-" if c == "-" else f"\\u{ord(c):04x}" for c in JS_WS)  # "-" is the \u2000-\u200a range
_DOT = "[^\\n\\r\\u2028\\u2029]"
_W = "[A-Za-z0-9_]"
_WB = f"(?:(?<={_W})(?!{_W})|(?<!{_W})(?={_W}))"  # JS \b: an ASCII word boundary
_NWB = f"(?:(?<={_W})(?={_W})|(?<!{_W})(?!{_W}))"


def _translate(pattern: str, flags: str) -> str:
    out: list[str] = []
    i, in_class = 0, False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt == "b" and not in_class:
                out.append(_WB)
            elif nxt == "B" and not in_class:
                out.append(_NWB)
            elif nxt == "s":
                out.append(_WS_CLASS if in_class else f"[{_WS_CLASS}]")
            elif nxt == "S":
                out.append(f"[^{_WS_CLASS}]" if not in_class else "\\S")
            elif nxt == "d":
                out.append("0-9" if in_class else "[0-9]")
            elif nxt == "D":
                out.append("\\D" if in_class else "[^0-9]")
            elif nxt == "w":
                out.append("A-Za-z0-9_" if in_class else "[A-Za-z0-9_]")
            elif nxt == "W":
                out.append("\\W" if in_class else "[^A-Za-z0-9_]")
            elif nxt == "u" and i + 2 < len(pattern) and pattern[i + 2] == "{":
                end = pattern.index("}", i)
                out.append(f"\\U{int(pattern[i + 3 : end], 16):08x}")
                i = end + 1
                continue
            else:
                out.append(ch + nxt)
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            out.append(ch)
        elif ch == "[":
            in_class = True
            out.append(ch)
            if pattern[i + 1 : i + 2] == "^":
                out.append("^")
                i += 1
            if pattern[i + 1 : i + 2] == "]":  # JS: [] matches nothing, []] is not a class with ]
                out.append("]")
                i += 1
        elif ch == "." and "s" not in flags:
            out.append(_DOT)
        elif ch == "$" and "m" not in flags:
            out.append("\\Z")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=4096)
def js_re(pattern: str, flags: str = "") -> regex.Pattern[str]:
    py = regex.V0  # Unicode mode for \\p{..}; \\b \\d \\w are made ASCII by _translate
    if "i" in flags:
        py |= regex.IGNORECASE
    if "s" in flags:
        py |= regex.DOTALL
    if "m" in flags:
        py |= regex.MULTILINE
    return regex.compile(_translate(pattern, flags), py)


def js_test(pattern: str, flags: str, text: str) -> bool:
    """/pattern/flags.test(text)"""
    return js_re(pattern, flags).search(text) is not None
