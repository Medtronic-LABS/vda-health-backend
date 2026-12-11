"""Group 7: old Jest specs for speech sanitisation and the Sarvam TTS payload, ported case by case.

Sources (old repo, reference commit bd54f35):
- src/voice/tts/sanitize-for-speech.spec.ts
- src/voice/tts/sarvam-tts.provider.spec.ts
- src/voice/tts/voice-sanitization.spec.ts

`global.fetch` is replaced by an httpx.MockTransport behind app.integrations.cassette.http_client(); the config
object passed to the TS constructors becomes env settings.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.core.config import reset_settings
from app.modules.voice import providers, service
from app.modules.voice.providers import SarvamTts, Synthesis
from app.modules.voice.speech import sanitize_for_speech
from tests.conftest import make_settings

# ── sanitize-for-speech.spec.ts ──


def test_speaks_scheme_acronyms_naturally_without_raw_links_or_markdown() -> None:
    spoken = sanitize_for_speech("**PM-JAY**\n- CSC पर पूछें।\n- https://beneficiary.nha.gov.in देखें।", "hi-IN")
    assert "आयुष्मान भारत योजना" in spoken
    assert "कॉमन सर्विस सेंटर" in spoken
    assert "वेबसाइट की जानकारी स्क्रीन पर देखें" in spoken
    assert not re.search(r"https?:|\*\*|^- ", spoken)


def test_preserves_medical_values_units_medicine_strengths_and_urgent_instructions() -> None:
    spoken = sanitize_for_speech("HbA1c 6.2%. Glucose 245 mg/dL. Telma 40 mg. तुरंत अस्पताल जाएँ। दवा बंद न करें।", "hi-IN")
    assert "एच बी ए वन सी 6.2%" in spoken
    assert "245 mg/dL" in spoken
    assert "Telma 40 mg" in spoken
    assert "तुरंत अस्पताल जाएँ" in spoken
    assert "दवा बंद न करें" in spoken


def test_keeps_meaningful_parentheses_and_removes_only_adjacent_duplicate_sentences() -> None:
    spoken = sanitize_for_speech("Metformin (500 mg) रात में लें। Metformin (500 mg) रात में लें। डॉक्टर से पूछें।", "hi-IN")
    assert spoken == "Metformin (500 mg) रात में लें। डॉक्टर से पूछें।"


def test_strips_bracketed_english_glosses_and_bureaucratic_acronyms() -> None:
    spoken = sanitize_for_speech(
        "आयुष्मान भारत (AB PM-JAY) में अधिकृत अस्पतालों (EHCP) और पात्रता (Eligibility) की जाँच करें। EHCP पर जाएँ।",
        "hi-IN",
    )
    assert "EHCP" not in spoken
    assert "AB PM-JAY" not in spoken
    assert "Eligibility" not in spoken
    assert "योजना से जुड़े अस्पताल" in spoken


# ── sarvam-tts.provider.spec.ts / voice-sanitization.spec.ts ──


def sarvam(monkeypatch: pytest.MonkeyPatch, model: str, audio: bytes, **extra: str) -> list[httpx.Request]:
    """new SarvamTtsProvider({ sarvamEnabled, sarvamApiKey, sarvamBaseUrl, sarvamBulbulTtsModel, sarvamTimeoutMs })
    + global.fetch = jest.fn().mockResolvedValue({ ok: true, json: { audios: [base64] } })."""
    reset_settings(
        make_settings(
            SARVAM_ENABLED="true",
            SARVAM_API_KEY="synthetic-key",
            SARVAM_BASE_URL="https://example.invalid",
            SARVAM_BULBUL_TTS_MODEL=model,
            SARVAM_TIMEOUT_MS="1000",
            **extra,
        )
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"audios": [base64.b64encode(audio).decode()]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    factory: Callable[[], httpx.AsyncClient] = lambda: client  # noqa: E731
    monkeypatch.setattr(providers, "http_client", factory)
    return requests


def body(request: httpx.Request) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(request.content)
    return parsed


async def test_passes_a_supported_voice_and_measured_pace_to_bulbul_v3(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = sarvam(monkeypatch, "bulbul:v3", b"synthetic audio")
    result = await SarvamTts().synthesize("नमस्ते", "hi-IN", "priya", 0.9)
    sent = body(requests[0])
    assert {k: sent[k] for k in ("speaker", "pace", "language_code", "model")} == {
        "speaker": "priya",
        "pace": 0.9,
        "language_code": "hi-IN",
        "model": "bulbul:v3",
    }
    assert result.audio_buffer.decode() == "synthetic audio"


async def test_does_not_pass_v3_voice_names_to_another_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = sarvam(monkeypatch, "bulbul:v2", b"audio")
    await SarvamTts().synthesize("Hello", "en-IN", "ishita", 0.9)
    assert body(requests[0])["speaker"] == "shubh"


async def test_sends_sanitized_speech_to_the_configured_provider_without_changing_values_or_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_settings(make_settings(VOICE_TTS_PROVIDER="sarvam", VOICE_TTS_FALLBACK_ENABLED="false"))
    calls: list[tuple[Any, ...]] = []

    class FakeTts:
        async def synthesize(self, *args: Any) -> Synthesis:
            calls.append(args)
            return Synthesis(b"audio", "audio/mpeg", "bulbul:v3")

    monkeypatch.setattr(service, "_tts", lambda _name: FakeTts())
    await service.synthesize(
        "**PM-JAY**: HbA1c 6.2%, Glucose 245 mg/dL. https://example.invalid\nतुरंत अस्पताल जाएँ।", "hi-IN", None, None
    )
    assert len(calls) == 1
    text = calls[0][0]
    assert "आयुष्मान भारत योजना" in text
    assert "245 mg/dL" in text
    assert "6.2%" in text
    assert "तुरंत अस्पताल जाएँ" in text
    assert "https://" not in text


async def test_passes_the_cleaned_text_into_the_actual_sarvam_request_body(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = sarvam(
        monkeypatch, "bulbul:v3", b"synthetic audio", VOICE_TTS_PROVIDER="sarvam", VOICE_TTS_FALLBACK_ENABLED="false"
    )
    await service.synthesize("PM-JAY के बारे में https://example.invalid देखें। Glucose 245 mg/dL।", "hi-IN", None, None)
    sent = body(requests[0])
    assert "आयुष्मान भारत योजना" in sent["text"]
    assert "245 mg/dL" in sent["text"]
    assert "https://" not in sent["text"]
    assert sent["language_code"] == "hi-IN"
