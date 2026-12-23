"""VoiceService: one configured primary attempt, then at most one configured fallback.
Ported from src/voice/voice.service.ts."""

from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.core.errors import HttpError, service_unavailable
from app.core.jstext import js_trim
from app.modules.voice.providers import (
    DhvaaniTts,
    SarvamStt,
    SarvamTts,
    SpeechToTextProviderError,
    SravaaniStt,
    Synthesis,
    TextToSpeechProviderError,
)
from app.modules.voice.speech import sanitize_for_speech

UNAVAILABLE = "Voice service is currently unavailable."


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def _public_error(category: str) -> HttpError:
    """new ServiceUnavailableException({ message, category }): the object is the response as is."""
    return HttpError({"message": UNAVAILABLE, "category": category}, 503, nest_builtin=True)


def _stt_category(error: BaseException) -> str:
    return error.category if isinstance(error, SpeechToTextProviderError) else "INFERENCE_FAILED"


def _tts_category(error: BaseException) -> str:
    return error.category if isinstance(error, TextToSpeechProviderError) else "SERVICE_UNAVAILABLE"


def stt_primary_provider(requested: str | None) -> str:
    return requested or get_settings().voice_stt_provider


def tts_primary_provider() -> str:
    return get_settings().voice_tts_provider


def tts_primary_model() -> str:
    return (
        "ARTPARK-IISc/DhVaani-0.5"
        if tts_primary_provider() == "dhvaani"
        else get_settings().sarvam_bulbul_tts_model or "bulbul:v3"
    )


def _stt(name: str) -> Any:
    return SravaaniStt() if name == "sravaani" else SarvamStt()


def _tts(name: str) -> Any:
    return DhvaaniTts() if name == "dhvaani" else SarvamTts()


async def transcribe(audio: bytes, mime_type: str, language_hint: str | None, requested: str | None) -> dict[str, Any]:
    if not audio:
        raise service_unavailable(UNAVAILABLE)
    settings = get_settings()
    primary = requested or settings.voice_stt_provider

    def response(result: Any, provider: str, fallback_used: bool, reason: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"transcript": result.transcript}
        if result.confidence is not None:
            out["confidence"] = result.confidence
        if result.detected_language is not None:
            out["detectedLanguage"] = result.detected_language
        out.update(
            {"provider": provider, "primaryProvider": primary, "model": result.model, "fallbackUsed": fallback_used}
        )
        if reason:
            out["fallbackReason"] = reason
        return out

    try:
        return response(await _stt(primary).transcribe(audio, mime_type, language_hint), primary, False)
    except Exception as primary_error:
        fallback = settings.voice_stt_fallback_provider
        if not (settings.voice_stt_fallback_enabled and fallback != primary):
            raise _public_error(_stt_category(primary_error)) from primary_error
        try:
            result = await _stt(fallback).transcribe(audio, mime_type, language_hint)
        except Exception:
            raise _public_error(_stt_category(primary_error)) from primary_error
        return response(result, fallback, True, _stt_category(primary_error))


async def synthesize(text: str | None, language_code: str | None, voice_id: str | None, pace: Any) -> dict[str, Any]:
    trimmed = js_trim(text) if isinstance(text, str) else None
    if not trimmed or _utf16_len(trimmed) > 2500:
        raise service_unavailable(UNAVAILABLE)
    spoken = sanitize_for_speech(trimmed, language_code or "hi-IN")
    if not spoken or _utf16_len(spoken) > 2500:
        raise service_unavailable(UNAVAILABLE)
    settings = get_settings()
    primary = tts_primary_provider()

    def response(result: Synthesis, provider: str, fallback_used: bool, reason: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "audioBuffer": result.audio_buffer,
            "mimeType": result.mime_type,
            "model": result.model,
            "provider": provider,
            "primaryProvider": primary,
            "fallbackUsed": fallback_used,
        }
        if reason:
            out["fallbackReason"] = reason
        return out

    try:
        return response(await _tts(primary).synthesize(spoken, language_code, voice_id, pace), primary, False)
    except Exception as primary_error:
        fallback = settings.voice_tts_fallback_provider
        if not (settings.voice_tts_fallback_enabled and fallback != primary):
            raise _public_error(_tts_category(primary_error)) from primary_error
        try:
            result = await _tts(fallback).synthesize(spoken, language_code, voice_id, pace)
        except Exception:
            raise _public_error(_tts_category(primary_error)) from primary_error
        return response(result, fallback, True, _tts_category(primary_error))
