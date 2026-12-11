"""Request body reading as Express body-parser does it (json, urlencoded; anything else leaves body = {})."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qsl

from fastapi import Request

from app.core.errors import bad_request


async def read_body(request: Request) -> Any:
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    raw = await request.body()
    if ctype == "application/json" or ctype.endswith("+json"):
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # body-parser reports V8's JSON.parse message here; the wording differs (parity: expected difference).
            raise bad_request(f"Invalid JSON: {exc.msg if isinstance(exc, json.JSONDecodeError) else exc}") from None
    if ctype == "application/x-www-form-urlencoded":
        return dict(parse_qsl(raw.decode("utf-8", "replace"), keep_blank_values=True))
    return {}
