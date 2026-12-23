"""ABDM gateway client: session token, ECDH key exchange and payload decryption, plus the Node/fetch semantics they
depend on.

Ported from:
  src/abdm/services/abdm-gateway-auth.service.ts  (AbdmGatewayAuthService)
  src/abdm/services/abdm-ecdh.service.ts          (AbdmEcdhService)

HTTP goes through `app.integrations.cassette.http_client()` (tests swap it for an httpx.MockTransport client). Errors
carry the messages Node's fetch gives (`fetch failed`, `This operation was aborted`, `Failed to parse URL from ...`),
because the health-record service returns the last error message as its provider error code.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import secrets
import time
import uuid
from typing import Any, TypedDict
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x448, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import Settings, get_settings
from app.core.jsjson import UNDEFINED, js_date_from_ms, js_iso, js_stringify
from app.core.jstext import js_str
from app.integrations.cassette import http_client
from app.modules.clinical.jsvalue import prop, truthy

# ---- Node / JavaScript semantics --------------------------------------------------------------------------------

_B64_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/-_")


def now_ms() -> int:
    """Date.now() (tests patch this)."""
    return int(time.time() * 1000)


def js_now_iso() -> str:
    """new Date().toISOString()"""
    return js_ms_iso(now_ms())


def js_ms_iso(ms: float) -> str:
    out = js_iso(js_date_from_ms(ms))
    if out is None:  # pragma: no cover - only for an Invalid Date, which Date.now() never gives
        raise ValueError("Invalid time value")
    return out


def tpl(value: Any) -> str:
    """`${value}` in a template literal."""
    return "undefined" if value is UNDEFINED else js_str(value)


def node_base64_decode(text: str) -> bytes:
    """Buffer.from(text, 'base64'): characters outside the base64/base64url alphabet are skipped, decoding stops at
    the first '=', and a dangling single character is dropped (checked against Node 22 on 30,000 random strings)."""
    chars: list[str] = []
    for c in text:
        if c == "=":
            break
        if c in _B64_ALPHABET:
            chars.append(c)
    t = "".join(chars).replace("-", "+").replace("_", "/")
    rest = len(t) % 4
    if rest == 1:
        t = t[:-1]
    elif rest:
        t += "=" * (4 - rest)
    return base64.b64decode(t)


_JS_WS = (  # StrWhiteSpaceChar: WhiteSpace and LineTerminator
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_RADIX = re.compile(r"0([xXoObB])([0-9a-fA-F]+)\Z")


def js_to_number(value: Any) -> float:
    """ToNumber for JSON-shaped values."""
    if value is UNDEFINED:
        return math.nan
    if value is None or value is False:
        return 0.0
    if value is True:
        return 1.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, list):
        return js_to_number(js_str(value))  # ToPrimitive: Array.prototype.toString
    if isinstance(value, dict):
        return math.nan  # "[object Object]"
    if isinstance(value, str):
        s = value.strip(_JS_WS)
        if s == "":
            return 0.0
        if s in ("Infinity", "+Infinity"):
            return math.inf
        if s == "-Infinity":
            return -math.inf
        m = _RADIX.match(s)
        if m:
            base = {"x": 16, "o": 8, "b": 2}[m.group(1).lower()]
            try:
                return float(int(m.group(2), base))
            except ValueError:
                return math.nan
        if _DECIMAL.match(s):
            return float(s)
        return math.nan
    return math.nan


def _to_uint8(value: Any) -> int:
    n = js_to_number(value)
    if math.isnan(n) or math.isinf(n):
        return 0
    return int(n) % 256


_MAX_ARRAY_LIKE = 2**31  # beyond this V8 fails the allocation ("Array buffer allocation failed")


def _from_array_like(get: Any, length: float) -> bytes:
    """Node's fromArrayLike: new Uint8Array(length) filled with ToUint8(obj[i])."""
    if length <= 0:
        return b""
    size = int(length)
    if size >= _MAX_ARRAY_LIKE:
        raise JsRangeError("Array buffer allocation failed")
    return bytes(_to_uint8(get(i)) for i in range(size))


class JsRangeError(Exception):
    """JavaScript RangeError."""

    pass


def _received(value: Any) -> str:
    if value is UNDEFINED:
        return "undefined"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return f"type boolean ({js_str(value)})"
    if isinstance(value, int | float):
        return f"type number ({js_str(value)})"
    return "an instance of Object"


def node_buffer_from(value: Any) -> bytes:
    """Buffer.from(value, 'base64') for a JSON-shaped value: strings are base64-decoded leniently; arrays and
    array-like objects copy their elements as bytes; `{type: 'Buffer', data: [...]}` copies `data`; anything else
    throws the TypeError Node throws."""
    if isinstance(value, str):
        return node_base64_decode(value)
    if isinstance(value, list):
        return _from_array_like(lambda i: value[i], len(value))
    if isinstance(value, dict):
        length = value.get("length", UNDEFINED)
        if length is not UNDEFINED:
            if not isinstance(length, int | float) or isinstance(length, bool):
                return b""
            return _from_array_like(lambda i: value.get(str(i), UNDEFINED), length)
        data = value.get("data", UNDEFINED)
        if value.get("type") == "Buffer" and isinstance(data, list):
            return _from_array_like(lambda i: data[i], len(data))
    raise TypeError(
        "The first argument must be of type string or an instance of Buffer, ArrayBuffer, or Array or an "
        f"Array-like Object. Received {_received(value)}"
    )


def node_utf8(data: bytes) -> str:
    """buffer.toString('utf8'): invalid sequences become U+FFFD (maximal subparts, as Python does)."""
    return data.decode("utf-8", "replace")


def _utf16_units(text: str) -> list[str]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return [raw[i : i + 2].decode("utf-16-le", "surrogatepass") for i in range(0, len(raw), 2)]


class _ConstantError(ValueError):
    pass


def _reject_constant(name: str) -> Any:
    raise _ConstantError(name)


def js_json_loads(text: str) -> Any:
    """JSON.parse(text) (no NaN/Infinity literals)."""
    return json.loads(text, parse_constant=_reject_constant)


def js_json_parse_error(text: str) -> str:
    """The SyntaxError message V8 (Node 22) gives for JSON.parse(text), for the three common shapes: input that ends
    early, extra data after the value, and an unexpected character (with V8's 10-character context). V8's more
    specific messages ("Expected ',' or ']' after array element", "Unterminated string", ...) are not reproduced."""
    try:
        js_json_loads(text)
    except _ConstantError as err:
        # NaN / Infinity / -Infinity: V8 stops at the first letter (approximated by the first occurrence)
        name = str(err)
        idx = text.find(name) + (1 if name.startswith("-") else 0)
        return (
            js_json_parse_error(text[:idx] + "\x00" + text[idx + 1 :])
            .replace("'\x00'", f"'{text[idx]}'")
            .replace("\x00", text[idx])
        )
    except json.JSONDecodeError as err:
        units = _utf16_units(text)
        at = err.pos
        literal = {"n": "null", "t": "true", "f": "false"}.get(text[at : at + 1])
        if err.msg == "Expecting value" and literal:
            # V8 scans the literal and fails at the first character that differs (or at the end of input)
            i = 0
            while i < len(literal) and at + i < len(text) and text[at + i] == literal[i]:
                i += 1
            at += i
        pos = len(text[:at].encode("utf-16-le", "surrogatepass")) // 2
        before = units[:pos]
        line = before.count("\n") + 1
        column = pos - (len(before) - before[::-1].index("\n") if "\n" in before else 0) + 1
        where = f"at position {pos} (line {line} column {column})"
        if err.msg == "Extra data":
            return f"Unexpected non-whitespace character after JSON {where}"
        if pos >= len(units) or not text[at:].strip(" \t\n\r"):
            return "Unexpected end of JSON input"
        token = units[pos]
        if len(units) < 21:
            return f"Unexpected token '{token}', \"{text}\" is not valid JSON"
        start, end = max(0, pos - 10), min(len(units), pos + 10)
        snippet = "".join(units[start:end])
        if start == 0:
            return f"Unexpected token '{token}', \"{snippet}\"... is not valid JSON"
        if end == len(units):
            return f"Unexpected token '{token}', ...\"{snippet}\" is not valid JSON"
        return f"Unexpected token '{token}', ...\"{snippet}\"... is not valid JSON"
    return ""  # pragma: no cover - only called after a parse failure


class FetchError(Exception):
    """An Error thrown by Node's fetch (or by the ported code itself): str(err) is err.message."""


ABORTED = "This operation was aborted"


def _check_url(url: str) -> None:
    """new Request(url) rejects a relative URL (missing scheme or host) with this TypeError."""
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        raise TypeError(f"Failed to parse URL from {url}")


_REDIRECTS = (301, 302, 303, 307, 308)
_BODY_HEADERS = ("content-type", "content-encoding", "content-language", "content-location")


async def fetch(url: str, *, headers: dict[str, str], body: str, timeout_s: float | None) -> httpx.Response:
    """fetch(url, { method: 'POST', headers, body, signal }) up to the response headers. With `timeout_s`, the
    AbortController fires after that many seconds (`timeout_s <= 0`: the signal is already aborted). Redirects are
    followed as undici does (at most 20; 303, and 301/302 after a POST, become a GET without body or body headers;
    a cross-origin hop drops Authorization). The returned response is still streaming; read it with `read_body`
    (and close it)."""
    _check_url(url)
    if timeout_s is not None and timeout_s <= 0:
        raise FetchError(ABORTED)
    client = http_client()
    method, content, hdrs = "POST", body.encode(), dict(headers)
    request = client.build_request(method, url, headers=hdrs, content=content)
    try:
        async with asyncio.timeout(timeout_s):
            response = await client.send(request, stream=True)
            redirects = 0
            while response.status_code in _REDIRECTS and "location" in response.headers:
                await response.aclose()
                if redirects == 20:
                    raise FetchError("fetch failed")
                redirects += 1
                target = response.request.url.join(response.headers["location"])
                status = response.status_code
                if (status == 303 and method not in ("GET", "HEAD")) or (status in (301, 302) and method == "POST"):
                    method, content = "GET", b""
                    hdrs = {k: v for k, v in hdrs.items() if k.lower() not in _BODY_HEADERS}
                if (target.scheme, target.host, target.port) != (
                    response.request.url.scheme,
                    response.request.url.host,
                    response.request.url.port,
                ):
                    hdrs = {k: v for k, v in hdrs.items() if k.lower() != "authorization"}
                request = client.build_request(method, target, headers=hdrs, content=content or None)
                response = await client.send(request, stream=True)
            return response
    except TimeoutError:
        raise FetchError(ABORTED) from None
    except httpx.HTTPError:
        raise FetchError("fetch failed") from None


async def read_body(response: httpx.Response, timeout_s: float | None = None) -> bytes:
    """await response.text()'s bytes; `timeout_s` is what is left of a still-armed abort signal."""
    try:
        if timeout_s is not None and timeout_s <= 0:
            raise FetchError(ABORTED)
        async with asyncio.timeout(timeout_s):
            return await response.aread()
    except TimeoutError:
        raise FetchError(ABORTED) from None
    except httpx.HTTPError:
        raise FetchError("terminated") from None
    finally:
        await response.aclose()


def read_text(response_body: bytes) -> str:
    """response.text(): UTF-8 with replacement, a leading BOM dropped."""
    text = node_utf8(response_body)
    return text[1:] if text.startswith("﻿") else text


def strip_trailing_slashes(url: str) -> str:
    """url.replace(/\\/+$/, '')"""
    return re.sub(r"/+\Z", "", url)


# ---- AbdmGatewayAuthService -------------------------------------------------------------------------------------


class AbdmGatewayAuthService:
    """Gateway session token (ABDM Gateway Session Auth API, section 3.2.1), cached until 60 s before expiry."""

    # ported from src/abdm/services/abdm-gateway-auth.service.ts
    def __init__(self, settings: Settings | None = None) -> None:
        self.logger = logging.getLogger("AbdmGatewayAuthService")
        self._settings = settings
        self.cached_access_token: Any = None
        self.token_expires_at: float = 0

    @property
    def config(self) -> Settings:
        return self._settings or get_settings()

    async def get_access_token(self) -> Any:
        now = now_ms()
        # Use cached token if it has at least 60 seconds of validity remaining (NaN never compares true)
        if truthy(self.cached_access_token) and self.token_expires_at > now + 60000:
            return self.cached_access_token
        return await self.authenticate()

    async def authenticate(self) -> Any:
        """POST /api/hiecm/gateway/v3/sessions"""
        c = self.config
        base_url, client_id, client_secret = c.abdm_base_url, c.abdm_client_id, c.abdm_client_secret
        if not truthy(base_url) or not truthy(client_id) or not truthy(client_secret):
            raise FetchError("ABDM gateway authentication parameters (base URL, client ID, client secret) missing")
        x_cm_id = c.abdm_x_cm_id

        url = f"{strip_trailing_slashes(str(base_url))}/api/hiecm/gateway/v3/sessions"
        request_id = str(uuid.uuid4())
        timestamp = js_now_iso()
        self.logger.info(f"[ABDM_AUTH] Requesting gateway session token for clientId={tpl(client_id)}")
        timeout_ms = js_or_number(c.abdm_timeout_ms, 10000)

        try:
            response = await fetch(
                url,
                headers={
                    "Content-Type": "application/json",
                    "REQUEST-ID": request_id,
                    "TIMESTAMP": timestamp,
                    "X-CM-ID": tpl(x_cm_id),
                },
                body=js_stringify(
                    {"clientId": client_id, "clientSecret": client_secret, "grantType": "client_credentials"}
                ),
                timeout_s=timeout_ms / 1000,
            )
            # clearTimeout(timer): the body is read without a deadline
            status = response.status_code
            text = read_text(await read_body(response))
            if not 200 <= status <= 299:
                self.logger.error(f"[ABDM_AUTH] Failed status={status} body={text}")
                raise FetchError(f"ABDM Gateway Auth failed status={status}: {text}")
            try:
                data = js_json_loads(text)
            except ValueError:
                raise FetchError(js_json_parse_error(text)) from None
            access_token = prop(data, "accessToken")
            if not truthy(access_token):
                raise FetchError("ABDM Gateway Auth response missing accessToken")
            expires_in = prop(data, "expiresIn")
            expires_in_seconds = expires_in if truthy(expires_in) else 1200
            self.cached_access_token = access_token
            self.token_expires_at = now_ms() + js_to_number(expires_in_seconds) * 1000
            self.logger.info(f"[ABDM_AUTH] Successfully authenticated. Token cached for {tpl(expires_in_seconds)}s")
            return access_token
        except Exception as err:
            self.logger.error(f"[ABDM_AUTH] Gateway authentication error: {err}")
            raise

    def clear_cache(self) -> None:
        self.cached_access_token = None
        self.token_expires_at = 0


def js_or_number(value: Any, default: float) -> float:
    """config value || default, as a number."""
    return js_to_number(value) if truthy(value) else default


# ---- AbdmEcdhService ----------------------------------------------------------------------------------------------


class DhPublicKey(TypedDict):
    expiry: str
    parameters: str
    keyValue: str


class DhKeyMaterial(TypedDict):
    cryptoAlg: str
    curve: str
    dhPublicKey: DhPublicKey
    nonce: str


class KeyPairResult(TypedDict):
    privateKeyBase64: str
    publicKeyBase64: str
    nonceBase64: str
    keyMaterial: DhKeyMaterial


def _der_element(data: bytes) -> bytes:
    """OpenSSL's DER decoder (behind crypto.createPrivateKey/createPublicKey) reads the first element and ignores
    any trailing bytes; `cryptography` rejects them. Cut the input to its first TLV."""
    if len(data) < 2:
        return data
    length, header = data[1], 2
    if length & 0x80:
        n = length & 0x7F
        if n == 0 or n > 4 or len(data) < 2 + n:
            return data
        length, header = int.from_bytes(data[2 : 2 + n], "big"), 2 + n
    return data[: header + length] if header + length <= len(data) else data


def _diffie_hellman(private_key: Any, public_key: Any) -> bytes:
    """crypto.diffieHellman({ privateKey, publicKey }): both keys X25519, X448 or EC on the same curve. (Node also does
    finite-field DH; the HIU private key is always our own X25519 key, so that pairing cannot occur.)"""
    if isinstance(private_key, x25519.X25519PrivateKey) and isinstance(public_key, x25519.X25519PublicKey):
        return private_key.exchange(public_key)
    if isinstance(private_key, x448.X448PrivateKey) and isinstance(public_key, x448.X448PublicKey):
        return private_key.exchange(public_key)
    if isinstance(private_key, ec.EllipticCurvePrivateKey) and isinstance(public_key, ec.EllipticCurvePublicKey):
        return private_key.exchange(ec.ECDH(), public_key)
    raise ValueError("Incompatible key types for Diffie-Hellman")


class AbdmEcdhService:
    """X25519 key pairs for the HIU data request and decryption of pushed entries (ECDH, HKDF-SHA256,
    AES-256-GCM), falling back to a plain base64 decode on any error."""

    # ported from src/abdm/services/abdm-ecdh.service.ts
    def __init__(self) -> None:
        self.logger = logging.getLogger("AbdmEcdhService")

    def generate_key_pair(self, expiry_hours: float = 24) -> KeyPairResult:
        private_key = x25519.X25519PrivateKey.generate()
        private_key_base64 = base64.b64encode(
            private_key.private_bytes(
                serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        ).decode()
        public_key_base64 = base64.b64encode(
            private_key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        ).decode()
        nonce = base64.b64encode(secrets.token_bytes(32)).decode()
        expiry = js_ms_iso(now_ms() + expiry_hours * 3600 * 1000)
        return {
            "privateKeyBase64": private_key_base64,
            "publicKeyBase64": public_key_base64,
            "nonceBase64": nonce,
            "keyMaterial": {
                "cryptoAlg": "ECDH",
                "curve": "Curve25519",
                "dhPublicKey": {
                    "expiry": expiry,
                    "parameters": "Curve25519/32byte random key",
                    "keyValue": public_key_base64,
                },
                "nonce": nonce,
            },
        }

    def decrypt_payload(
        self,
        *,
        encrypted_content_base64: Any,
        hiu_private_key_base64: Any,
        sender_public_key_base64: Any,
        hiu_nonce_base64: Any,
        sender_nonce_base64: Any,
    ) -> str:
        try:
            private_key = serialization.load_der_private_key(
                _der_element(node_buffer_from(hiu_private_key_base64)), None
            )
            sender_public_key = serialization.load_der_public_key(
                _der_element(node_buffer_from(sender_public_key_base64))
            )
            shared_secret = _diffie_hellman(private_key, sender_public_key)
            salt = node_buffer_from(hiu_nonce_base64) + node_buffer_from(sender_nonce_base64)
            derived_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"").derive(shared_secret)
            encrypted = node_buffer_from(encrypted_content_base64)
            if len(encrypted) > 28:
                iv, tag, ciphertext = encrypted[:12], encrypted[-16:], encrypted[12:-16]
                return node_utf8(AESGCM(derived_key).decrypt(iv, ciphertext + tag, None))
            return node_utf8(encrypted)
        except Exception as err:
            self.logger.warning(f"[ECDH] GCM Decryption fallback to UTF-8 Base64 decode: {err}")
            return node_utf8(node_buffer_from(encrypted_content_base64))
