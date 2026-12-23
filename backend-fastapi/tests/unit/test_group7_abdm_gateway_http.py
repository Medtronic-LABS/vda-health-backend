"""ABDM gateway HTTP behaviour (AbdmGatewayAuthService, AbdmHealthRecordService.fetchRecords /
requestHealthInformation / processPushedDataNotification / notifyDataTransferStatus), differential against the old
compiled code.

Fixture `tests/fixtures/abdm_gateway_old_backend.json` was produced by
a Node script (gen_gateway_fixture.js, kept outside this repo)
(`node gen_gateway_fixture.js <fixture>`). It loads the NestJS build (bd54f35) dist/abdm/services/*.js read-only and runs each scenario
script with Node's real fetch against a throwaway HTTP server on 127.0.0.1 (any other host is blocked), recording every
request the old code sends and what each call returns or throws. Here the same scripts run against the port with an
httpx.MockTransport serving the same scripted responses (including slow headers/bodies for the abort-signal paths
and an unreachable host for "fetch failed"). Volatile values (REQUEST-ID uuids, TIMESTAMP/doneAt/expiry/fetchedAt
around "now", key material) are checked for shape and masked before comparison; elapsed times are compared to
check the abort timers and the 2^attempt*200 ms back-off.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.jsjson import UNDEFINED, js_new_date, js_stringify, to_jsonable
from app.modules.clinical import abdm_gateway, health_records
from app.modules.clinical.abdm_gateway import AbdmEcdhService, AbdmGatewayAuthService
from app.modules.clinical.health_records import AbdmHealthRecordService

FIXTURE = json.loads((Path(__file__).parent.parent / "fixtures" / "abdm_gateway_old_backend.json").read_text())
SCENARIOS = FIXTURE["scenarios"]
GATEWAY, REFUSED = "http://gateway.test", "http://refused.test"
CONFIG_NAMES = {
    "abdmBaseUrl": "abdm_base_url",
    "abdmClientId": "abdm_client_id",
    "abdmClientSecret": "abdm_client_secret",
    "abdmHiuId": "abdm_hiu_id",
    "abdmXCmId": "abdm_x_cm_id",
    "abdmCallbackUrl": "abdm_callback_url",
    "abdmTimeoutMs": "abdm_timeout_ms",
    "abdmMaxRetries": "abdm_max_retries",
}
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
KEY_FIELDS = {"privateKeyBase64", "publicKeyBase64", "nonceBase64", "keyValue", "nonce"}


def _mask(value: Any, run_at: datetime) -> Any:
    """Mask per-run values: uuids, timestamps near the run time (now, now+24h key expiry, now-365d default range
    start), and key material (kept as its decoded length)."""
    if isinstance(value, dict):
        return {
            k: f"<b64:{len(base64.b64decode(v))}>" if k in KEY_FIELDS and isinstance(v, str) else _mask(v, run_at)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask(v, run_at) for v in value]
    if isinstance(value, str):
        if UUID.match(value):
            return "<uuid>"
        if ISO.match(value):
            t = datetime.fromisoformat(value.replace("Z", "+00:00"))
            for label, ref in (("now", run_at), ("now+24h", run_at + timedelta(hours=24))):
                if abs(t - ref) < timedelta(minutes=5):
                    return f"<{label}>"
            if abs(t - (run_at - timedelta(days=365))) < timedelta(minutes=5):
                return "<now-365d>"
    return value


def _normalise_request(req: dict[str, Any], run_at: datetime) -> dict[str, Any]:
    headers = {k: v for k, v in req["headers"].items() if v is not None}
    if "request-id" in headers:
        assert UUID.match(headers["request-id"])
    if "timestamp" in headers:
        assert ISO.match(headers["timestamp"])
        headers["timestamp"] = "<ts>"
    try:
        body: Any = json.loads(req["body"]) if req["body"] else req["body"]
    except ValueError:
        body = req["body"]
    return {
        "path": req["path"],
        "method": req["method"],
        "headers": _mask(headers, run_at),
        "body": _mask(body, run_at),
    }


class Gateway:
    """The scripted gateway: same responses, in order, per endpoint as the Node fixture's server."""

    def __init__(self, responses: dict[str, list[dict[str, Any]]]) -> None:
        self.script = json.loads(json.dumps(responses))
        self.log: list[dict[str, Any]] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "refused.test":
            raise httpx.ConnectError("connect ECONNREFUSED", request=request)
        p = request.url.path
        key = next((k for k in ("sessions", "request", "notify") if p.endswith("/" + k)), "other")
        h = request.headers
        self.log.append(
            {
                "path": p,
                "method": request.method,
                "headers": {
                    n: h.get(n)
                    for n in ("content-type", "request-id", "timestamp", "x-cm-id", "x-hiu-id", "authorization")
                },
                "body": request.content.decode(),
            }
        )
        r = (self.script.get(key) or [None]).pop(0) if self.script.get(key) else None
        r = r or {"status": 599, "body": "no scripted response"}
        await asyncio.sleep(r.get("delayHeadersMs", 0) / 1000)
        body, delay = r["body"].encode(), r.get("delayBodyMs", 0) / 1000

        async def stream() -> AsyncIterator[bytes]:
            await asyncio.sleep(delay)
            yield body

        headers = {"content-type": "text/plain; charset=utf-8", **r.get("headers", {})}
        if r.get("headers", {}).get("location"):
            headers["location"] = r["headers"]["location"].replace("{alt}", "http://alt.test")
        return httpx.Response(r["status"], headers=headers, content=stream())


def _config(scenario: dict[str, Any]) -> Any:
    raw = {**FIXTURE["base"], **scenario.get("config", {})}
    values = {}
    for js_name, py_name in CONFIG_NAMES.items():
        v = raw.get(js_name)
        if isinstance(v, str):
            v = v.replace("{gateway}", GATEWAY).replace("{refused}", REFUSED)
        values[py_name] = v
    return SimpleNamespace(**values)


def _sender() -> tuple[x25519.X25519PrivateKey, str, str]:
    priv = x25519.X25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv, base64.b64encode(pub).decode(), base64.b64encode(abdm_gateway.secrets.token_bytes(32)).decode()


def hip_encrypt(obj: Any, tx: Any, sender: tuple[x25519.X25519PrivateKey, str, str]) -> str:
    """What an HIP does (same as the Node generator): X25519 with the HIU key, HKDF-SHA256, AES-256-GCM."""
    hiu_pub = serialization.load_der_public_key(base64.b64decode(tx["keyPair"]["publicKeyBase64"]))
    shared = sender[0].exchange(cast(x25519.X25519PublicKey, hiu_pub))
    salt = base64.b64decode(tx["keyPair"]["nonceBase64"]) + base64.b64decode(sender[2])
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"").derive(shared)
    iv = abdm_gateway.secrets.token_bytes(12)
    return base64.b64encode(iv + AESGCM(key).encrypt(iv, js_stringify(obj).encode(), None)).decode()


async def _run(scenario: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> tuple[list[dict[str, Any]], Gateway]:
    gateway = Gateway(scenario["responses"])
    client = httpx.AsyncClient(transport=httpx.MockTransport(gateway.handle))
    monkeypatch.setattr(abdm_gateway, "http_client", lambda: client)
    offset = [0]
    clock = lambda: int(time.time() * 1000) + offset[0]  # noqa: E731
    monkeypatch.setattr(abdm_gateway, "now_ms", clock)
    monkeypatch.setattr(health_records, "now_ms", clock)
    cfg = _config(scenario)
    auth = AbdmGatewayAuthService(cfg)
    svc = AbdmHealthRecordService(cfg, auth, AbdmEcdhService())
    last_tx: Any = None
    results: list[dict[str, Any]] = []
    for a in scenario["actions"]:
        t0 = time.monotonic()
        op = a["op"]
        try:
            r: Any = None
            if op == "authenticate":
                r = await auth.authenticate()
            elif op == "getAccessToken":
                r = await auth.get_access_token()
            elif op == "clearCache":
                auth.clear_cache()
            elif op == "advanceClockMs":
                offset[0] += a["ms"]
            elif op == "fetchRecords":
                req = dict(a["request"])
                for k in ("dateRangeStart", "dateRangeEnd"):
                    if k in req:
                        req[k] = js_new_date(req[k])
                before = len(gateway.log)
                r = await svc.fetch_records(cast(Any, req))
                hi = [entry for entry in gateway.log[before:] if entry["path"].endswith("/request")]
                if hi:
                    last_tx = hi[-1]["headers"]["request-id"]
            elif op == "transactionState":
                state = svc.get_transaction_state(last_tx)
                r = json.loads(js_stringify(to_jsonable(state))) if state else None
            elif op == "push":
                p = json.loads(json.dumps(a["payload"]))
                tx = svc.get_transaction_state(last_tx)
                sender = _sender()
                if p.get("transactionId") == "$last":
                    p["transactionId"] = last_tx
                if p.get("keyMaterial") == "$sender":
                    p["keyMaterial"] = {
                        "cryptoAlg": "ECDH",
                        "curve": "Curve25519",
                        "dhPublicKey": {
                            "expiry": "2026-12-31T00:00:00.000Z",
                            "parameters": "Curve25519/32byte random key",
                            "keyValue": sender[1],
                        },
                        "nonce": sender[2],
                    }
                for e in p["entries"] if isinstance(p.get("entries"), list) else []:
                    content = e.get("content") if isinstance(e, dict) else None
                    if isinstance(content, dict) and "$encrypt" in content:
                        e["content"] = hip_encrypt(content["$encrypt"], tx, sender)
                    elif isinstance(content, dict) and "$plain" in content:
                        e["content"] = base64.b64encode(js_stringify(content["$plain"]).encode()).decode()
                r = await svc.process_pushed_data_notification(p)
            results.append({"op": op, "result": r, "elapsedMs": (time.monotonic() - t0) * 1000})
        except Exception as err:
            results.append({"op": op, "throws": str(err), "elapsedMs": (time.monotonic() - t0) * 1000})
    return results, gateway


# Thrown messages that differ only in wording the HTTP layer never shows (both are plain 500s from the callback).
ITERATION_MESSAGES = {"entries is not iterable": "object is not iterable"}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["name"] for s in SCENARIOS])
async def test_gateway_scenario_matches_old_backend(scenario: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    results, gateway = await _run(scenario, monkeypatch)
    node_run = datetime.fromisoformat(scenario["ranAt"].replace("Z", "+00:00"))
    py_run = datetime.now(UTC)

    assert [_normalise_request(r, py_run) for r in gateway.log] == [
        _normalise_request(r, node_run) for r in scenario["requests"]
    ]
    assert len(results) == len(scenario["results"])
    for mine, old in zip(results, scenario["results"], strict=True):
        assert mine["op"] == old["op"]
        if "throws" in old:
            assert "throws" in mine, mine
            assert mine["throws"] == ITERATION_MESSAGES.get(old["throws"], old["throws"])
        else:
            assert "throws" not in mine, mine
            assert _mask(mine["result"], py_run) == _mask(old["result"], node_run)
        # abort timers and back-off: same elapsed time within scheduling noise
        tolerance = max(250.0, old["elapsedMs"] * 0.25)
        assert abs(mine["elapsedMs"] - old["elapsedMs"]) < tolerance, (mine["elapsedMs"], old["elapsedMs"])


async def test_pushed_bundles_are_stored_on_the_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """The callback router and the 'IHealthRecordService' factory share one AbdmHealthRecordService per process."""
    from app.modules.clinical.health_records import abdm_health_record_service, health_record_service

    assert abdm_health_record_service() is abdm_health_record_service()
    monkeypatch.setattr(
        health_records, "development_health_record_service", lambda db: SimpleNamespace(fetch_records=None)
    )
    from app.core.config import get_settings

    settings = get_settings()
    for name, value in {
        "abdm_enabled": True,
        "abdm_base_url": GATEWAY,
        "abdm_client_id": "c",
        "abdm_client_secret": "s",
        "abdm_hiu_id": "h",
    }.items():
        monkeypatch.setattr(type(settings), name, property(lambda self, v=value: v))
    assert health_record_service(cast(Any, None)) is abdm_health_record_service()


def test_undefined_marker_is_not_a_transaction_key() -> None:
    svc = AbdmHealthRecordService(cast(Any, SimpleNamespace()))
    assert svc.get_transaction_state(UNDEFINED) is None
    assert svc.get_transaction_state({"a": 1}) is None
