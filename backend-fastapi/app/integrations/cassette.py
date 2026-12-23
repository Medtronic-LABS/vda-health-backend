"""Record/replay for outbound AI calls, the Python twin of parity/ai_cassette.cjs (parity check 3).

PARITY_AI_MODE=replay  answer Gemini/Sarvam/Sravaani/Dhvaani calls from PARITY_AI_DIR only; a miss gets HTTP 599
PARITY_AI_MODE=record  call the real provider and save the exchange (keys stripped)
(unset)                pass through

Keys are computed exactly as the Node layer does: sha256("METHOD\\nURL-without-key\\ncanonical JSON body")[:24], plus a
per-process counter for repeated identical calls. Because the old backend recorded these files, a hit proves the new
backend sent the same prompt, schema and parameters.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.core.jsjson import js_stringify

logger = logging.getLogger("parity-ai")

DEFAULT_HOSTS = "generativelanguage.googleapis.com,api.sarvam.ai"
_SECRET_PARAMS = ("key", "api_key", "apikey")


def _canonical(value: Any) -> Any:
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    if isinstance(value, dict):
        return {k: _canonical(value[k]) for k in sorted(value)}
    return value


def clean_url(url: str) -> str:
    """new URL(u) with key/api_key/apikey removed, then toString()."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _SECRET_PARAMS]
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), parts.fragment))


def normalised_body(text: str) -> str:
    try:
        return js_stringify(_canonical(json.loads(text)))
    except (ValueError, TypeError):
        return text


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def cassette_key(method: str, url: str, body_text: str) -> str:
    # Per-run ids (e.g. the mobile user id in the RBAC prompt block) must not change the key; same rule as normalise.py.
    norm = _UUID.sub("<uuid>", normalised_body(body_text))
    return hashlib.sha256(f"{method}\n{url}\n{norm}".encode()).hexdigest()[:24]


class CassetteTransport(httpx.AsyncBaseTransport):
    def __init__(self, mode: str, directory: Path, hosts: set[str], inner: httpx.AsyncBaseTransport) -> None:
        self.mode, self.dir, self.hosts, self.inner = mode, directory, hosts, inner
        self.counters: Counter[str] = Counter()

    def _hosts(self) -> set[str]:
        extra = set()
        for var in ("SRAVAANI_BASE_URL", "DHVAANI_BASE_URL"):
            value = os.environ.get(var)
            if value:
                extra.add(urlsplit(value).netloc)
        return self.hosts | extra

    def _body_text(self, request: httpx.Request) -> str:
        content = request.content
        if not content:
            return ""
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/form-data"):
            return _multipart_text(request)
        try:
            return content.decode()
        except UnicodeDecodeError:
            return f"bytes:sha256={hashlib.sha256(content).hexdigest()}"

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host not in self._hosts():
            return await self.inner.handle_async_request(request)
        await request.aread()
        method, url = request.method.upper(), clean_url(str(request.url))
        text = self._body_text(request)
        key = cassette_key(method, url, text)
        self.counters[key] += 1
        file = self.dir / f"{key}-{self.counters[key]}.json"
        if self.mode == "replay":
            if not file.exists():
                logger.error("[parity-ai] MISS %s %s -> %s", method, url, file.name)
                miss_dir = os.environ.get("PARITY_AI_MISS_DIR")
                if miss_dir:  # keep the unmatched request (key already stripped from the URL) for diffing
                    Path(miss_dir).mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - parity tooling only
                    (Path(miss_dir) / file.name).write_text(json.dumps({"url": url, "body": text}, ensure_ascii=False))
                return httpx.Response(599, json={"error": "parity cassette miss"}, request=request)
            rec = json.loads(file.read_text())["response"]
            body = base64.b64decode(rec["bodyBase64"]) if rec.get("bodyBase64") is not None else rec["body"].encode()
            return httpx.Response(rec["status"], headers=rec["headers"], content=body, request=request)
        response = await self.inner.handle_async_request(request)
        raw = await response.aread()
        ctype = response.headers.get("content-type", "")
        norm = normalised_body(text)
        stored = (
            {"body": raw.decode("utf-8", "replace")}
            if ("json" in ctype or "text" in ctype)
            else {"bodyBase64": base64.b64encode(raw).decode()}
        )
        self.dir.mkdir(parents=True, exist_ok=True)
        file.write_text(
            json.dumps(
                {
                    "request": {
                        "method": method,
                        "url": url,
                        "body": norm if len(norm) <= 200000 else f"<{len(norm)} chars>",
                    },
                    "response": {"status": response.status_code, "headers": {"content-type": ctype}, **stored},
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return httpx.Response(response.status_code, headers=response.headers, content=raw, request=request)


def _multipart_text(request: httpx.Request) -> str:
    """The Node layer hashes FormData as JSON [[name, value | "file:<name>:<type>:sha256=<hex>"], ...]."""
    parts = getattr(request, "_vda_form_parts", None)
    if parts is None:
        return f"bytes:sha256={hashlib.sha256(request.content).hexdigest()}"
    out = []
    for name, value in parts:
        if isinstance(value, str):
            out.append([name, value])
        else:
            filename, data, ctype = value
            out.append([name, f"file:{filename or ''}:{ctype or ''}:sha256={hashlib.sha256(data).hexdigest()}"])
    return js_stringify(out)


def transport_from_env() -> httpx.AsyncBaseTransport:
    inner: httpx.AsyncBaseTransport = httpx.AsyncHTTPTransport()
    mode = os.environ.get("PARITY_AI_MODE", "")
    if mode not in ("record", "replay"):
        return inner
    directory = Path(os.environ.get("PARITY_AI_DIR") or Path(__file__).resolve().parents[2] / "golden" / "ai_cassettes")
    hosts = {h.strip() for h in os.environ.get("PARITY_AI_HOSTS", DEFAULT_HOSTS).split(",") if h.strip()}
    logger.info("[parity-ai] mode=%s dir=%s", mode, directory)
    return CassetteTransport(mode, directory, hosts, inner)


_client: httpx.AsyncClient | None = None


def http_client() -> httpx.AsyncClient:
    """One shared client for provider calls. Timeouts are set per request, as the old code's AbortController does."""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(transport=transport_from_env(), timeout=None)  # noqa: S113 - per-request timeouts, as the old AbortController
    return _client


async def close_http_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def post_form(
    url: str, parts: list[tuple[str, Any]], *, headers: dict[str, str] | None = None, timeout_s: float
) -> httpx.Response:
    """fetch(url, { method: 'POST', body: FormData }) with the parts in FormData order: text parts are
    (name, value), file parts (name, (filename, bytes, mimeType)). The order is recorded so the cassette key matches
    the Node layer's FormData entries."""
    files = [(name, (None, value)) if isinstance(value, str) else (name, value) for name, value in parts]
    client = http_client()
    request = client.build_request("POST", url, files=files, headers=headers, timeout=timeout_s)
    request._vda_form_parts = parts  # type: ignore[attr-defined]
    return await client.send(request)
