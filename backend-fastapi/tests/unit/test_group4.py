"""Phase 2 group 4 unit tests: the Gemini provider used by prescription and report extraction.

Ported from src/ai/providers/gemini/gemini.provider.spec.ts (GeminiProvider key failover). `global.fetch` is
replaced by an httpx.MockTransport behind app.integrations.cassette.http_client().
Medical reports: tests/unit/test_group4_reports.py. Prescriptions (all DB flows): tests/integration/test_api_group4.py.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from app.core.config import reset_settings
from app.integrations import ai
from app.integrations.ai import GeminiProvider, GenerateOptions
from tests.conftest import make_settings

VALID = '{"summary":"Short answer","sections":[],"cards":[],"actions":[]}'


def json_response(body: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": body}]}}], "usageMetadata": {}})


def error_response(status: int) -> httpx.Response:
    return httpx.Response(status, json={})


def configure(monkeypatch: pytest.MonkeyPatch, keys: dict[str, str], responses: list[httpx.Response]) -> list[str]:
    """config([...]) + global.fetch = jest.fn().mockResolvedValue...: returns the list of called URLs."""
    reset_settings(
        make_settings(**keys, GEMINI_TIMEOUT_MS="100", GEMINI_MAX_RETRIES="1", GEMINI_KEY_COOLDOWN_SECONDS="60")
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return responses[min(len(calls), len(responses)) - 1]

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    factory: Callable[[], httpx.AsyncClient] = lambda: client  # noqa: E731
    monkeypatch.setattr(ai, "http_client", factory)
    return calls


async def test_uses_the_primary_key_when_it_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = configure(monkeypatch, {"GEMINI_API_KEY_1": "one"}, [json_response(VALID)])
    result = await GeminiProvider().generate("x", GenerateOptions(response_format="json"))
    assert result.json is not None and result.json["summary"] == "Short answer"
    assert len(calls) == 1


async def test_fails_over_from_429_to_the_next_configured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = configure(
        monkeypatch,
        {"GEMINI_API_KEY_1": "one", "GEMINI_API_KEY_2": "two"},
        [error_response(429), json_response(VALID)],
    )
    result = await GeminiProvider().generate("x", GenerateOptions(response_format="json"))
    assert result.json is not None and result.json["summary"] == "Short answer"
    assert len(calls) == 2
    assert calls[0].endswith("key=one") and calls[1].endswith("key=two")


async def test_does_not_rotate_keys_for_a_request_error(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = configure(monkeypatch, {"GEMINI_API_KEY_1": "one", "GEMINI_API_KEY_2": "two"}, [error_response(400)])
    with pytest.raises(Exception, match="status 400"):
        await GeminiProvider().generate("x")
    assert len(calls) == 1


async def test_parses_a_markdown_wrapped_valid_json_transport_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch, {"GEMINI_API_KEY_1": "one"}, [json_response("```json\n" + VALID + "\n```")])
    result = await GeminiProvider().generate("x", GenerateOptions(response_format="json"))
    assert result.json == json.loads(VALID)
