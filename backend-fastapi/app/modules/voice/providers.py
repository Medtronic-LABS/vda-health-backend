"""STT/TTS providers: self-hosted SraVaani (STT) and DhVaani (TTS) first, Sarvam as the controlled fallback.
Ported from src/voice/stt/*.provider.ts and src/voice/tts/*.provider.ts."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.jstext import js_trim
from app.integrations.cassette import http_client, post_form

STT_CATEGORIES = (
    "NOT_CONFIGURED", "SERVICE_UNAVAILABLE", "TIMEOUT", "UNSUPPORTED_AUDIO", "AUDIO_DECODE_FAILED", "INVALID_AUDIO",
    "MODEL_INFERENCE_FAILED", "MODEL_UNAVAILABLE", "PROVIDER_TIMEOUT", "INFERENCE_FAILED",
)  # fmt: skip
TTS_CATEGORIES = (
    "NOT_CONFIGURED", "SERVICE_UNAVAILABLE", "PROVIDER_TIMEOUT", "MODEL_UNAVAILABLE", "REFERENCE_UNAVAILABLE",
    "MODEL_INFERENCE_FAILED", "INVALID_TEXT",
)  # fmt: skip


class SpeechToTextProviderError(Exception):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


class TextToSpeechProviderError(Exception):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


@dataclass
class Transcription:
    transcript: str
    model: str
    confidence: float | None = None
    detected_language: str | None = None


@dataclass
class Synthesis:
    audio_buffer: bytes
    mime_type: str
    model: str


def _mime(value: str | None) -> str:
    return (value or "audio/webm").split(";", 1)[0].lower()


def _extension(mime: str) -> str:
    if mime in ("audio/mp4", "audio/x-m4a"):
        return ".m4a"
    if mime == "audio/mpeg":
        return ".mp3"
    if mime == "audio/ogg":
        return ".ogg"
    if mime in ("audio/wav", "audio/x-wav"):
        return ".wav"
    return ".webm"


def _number(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _detail(response: httpx.Response) -> dict[str, Any]:
    """(await response.json().catch(() => undefined))?.detail"""
    try:
        body = response.json()
    except (ValueError, json.JSONDecodeError):
        return {}
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, dict) else {}


# ---- STT -------------------------------------------------------------------------------------------------------


class SarvamStt:
    name = "sarvam"

    async def transcribe(self, audio: bytes, mime_type: str, language_hint: str | None) -> Transcription:
        settings = get_settings()
        if not settings.sarvam_enabled or not settings.sarvam_api_key:
            raise SpeechToTextProviderError("NOT_CONFIGURED", "Sarvam STT is not configured.")
        mime = _mime(mime_type)
        # The old code maps these four explicitly; anything else is .webm
        ext = (
            ".m4a" if mime in ("audio/mp4", "audio/x-m4a")
            else ".ogg" if mime == "audio/ogg"
            else ".wav" if mime in ("audio/wav", "audio/x-wav")
            else ".mp3" if mime == "audio/mpeg"
            else ".webm"
        )  # fmt: skip
        model = settings.sarvam_saaras_stt_model or "saaras:v3"
        parts: list[tuple[str, Any]] = [
            ("file", (f"recording{ext}", audio, mime)),
            ("model", model),
            ("mode", "transcribe"),
        ]
        if language_hint:
            parts.append(("language_code", language_hint))
        try:
            response = await post_form(
                f"{settings.sarvam_base_url}/speech-to-text",
                parts,
                headers={"api-subscription-key": settings.sarvam_api_key},
                timeout_s=settings.sarvam_timeout_ms / 1000,
            )
            if not response.is_success:
                raise SpeechToTextProviderError(
                    "UNSUPPORTED_AUDIO" if response.status_code == 415 else "SERVICE_UNAVAILABLE",
                    f"Sarvam STT returned HTTP {response.status_code}.",
                )
            data = response.json()
        except SpeechToTextProviderError:
            raise
        except httpx.TimeoutException:
            raise SpeechToTextProviderError("TIMEOUT", "Sarvam STT timed out.") from None
        except Exception:
            raise SpeechToTextProviderError("SERVICE_UNAVAILABLE", "Sarvam STT is unavailable.") from None
        transcript = js_trim(data["transcript"]) if isinstance(data.get("transcript"), str) else ""
        if not transcript:
            raise SpeechToTextProviderError("INFERENCE_FAILED", "Sarvam returned an empty transcript.")
        return Transcription(
            transcript=transcript,
            detected_language=data["language_code"] if isinstance(data.get("language_code"), str) else None,
            confidence=_number(data.get("confidence")),
            model=model,
        )


class SravaaniStt:
    name = "sravaani"
    logger = logging.getLogger("SravaaniSttProvider")

    def _log(self, category: str, mime: str, ext: str, size: int, stage: str, status: int | None = None) -> None:
        self.logger.warning(
            "SraVaani STT failure status=%s category=%s mimeType=%s extension=%s audioBytes=%s failureStage=%s",
            status if status is not None else "request_error", category, mime, ext, size, stage,
        )  # fmt: skip

    async def transcribe(self, audio: bytes, mime_type: str, language_hint: str | None) -> Transcription:
        settings = get_settings()
        mime = _mime(mime_type)
        ext = _extension(mime)
        parts: list[tuple[str, Any]] = [("audio", (f"recording{ext}", audio, mime))]
        if language_hint:
            parts.append(("language_hint", language_hint))
        try:
            response = await post_form(
                f"{settings.sravaani_base_url}/transcribe", parts, timeout_s=settings.voice_stt_timeout_ms / 1000
            )
            if not response.is_success:
                detail = _detail(response)
                category = detail.get("category")
                if category not in STT_CATEGORIES:
                    category = "UNSUPPORTED_AUDIO" if response.status_code == 415 else "SERVICE_UNAVAILABLE"
                stage = str(detail["stage"]) if isinstance(detail.get("stage"), str) else "sravaani_http"
                self._log(category, mime, ext, len(audio), stage, response.status_code)
                raise SpeechToTextProviderError(category, f"SraVaani STT returned HTTP {response.status_code}.")
            data = response.json()
            transcript = js_trim(data["transcript"]) if isinstance(data.get("transcript"), str) else ""
            if not transcript:
                raise SpeechToTextProviderError("INFERENCE_FAILED", "SraVaani returned an empty transcript.")
            return Transcription(
                transcript=transcript,
                detected_language=data["detected_language"] if isinstance(data.get("detected_language"), str) else None,
                confidence=_number(data.get("confidence")),
                model=data["model"] if isinstance(data.get("model"), str) else "ARTPARK-IISc/SraVaani-0.5-live",
            )
        except SpeechToTextProviderError:
            raise
        except httpx.TimeoutException:
            self._log("PROVIDER_TIMEOUT", mime, ext, len(audio), "sravaani_request")
            raise SpeechToTextProviderError("PROVIDER_TIMEOUT", "SraVaani STT timed out.") from None
        except Exception:
            self._log("SERVICE_UNAVAILABLE", mime, ext, len(audio), "sravaani_request")
            raise SpeechToTextProviderError("SERVICE_UNAVAILABLE", "SraVaani STT is unavailable.") from None


# ---- TTS -------------------------------------------------------------------------------------------------------


class SarvamTts:
    name = "sarvam"

    async def synthesize(self, text: str, language_code: str | None, voice_id: str | None, pace: Any) -> Synthesis:
        settings = get_settings()
        if not settings.sarvam_enabled or not settings.sarvam_api_key:
            raise TextToSpeechProviderError("NOT_CONFIGURED", "Sarvam TTS is not configured.")
        model = settings.sarvam_bulbul_tts_model or "bulbul:v3"
        body: dict[str, Any] = {
            "text": text,
            "language_code": language_code or "hi-IN",
            "model": model,
            "speaker": (voice_id or "shubh") if model == "bulbul:v3" else "shubh",
        }
        if pace is not None:
            body["pace"] = pace
        body["output_audio_codec"] = "mp3"
        try:
            response = await http_client().post(
                f"{settings.sarvam_base_url}/text-to-speech",
                content=json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(),
                headers={"api-subscription-key": settings.sarvam_api_key, "Content-Type": "application/json"},
                timeout=settings.sarvam_timeout_ms / 1000,
            )
            if not response.is_success:
                raise TextToSpeechProviderError(
                    "SERVICE_UNAVAILABLE", f"Sarvam TTS returned HTTP {response.status_code}."
                )
        except TextToSpeechProviderError:
            raise
        except httpx.TimeoutException:
            raise TextToSpeechProviderError("PROVIDER_TIMEOUT", "Sarvam TTS timed out.") from None
        except Exception:
            raise TextToSpeechProviderError("SERVICE_UNAVAILABLE", "Sarvam TTS is unavailable.") from None
        data = response.json()  # outside the old try: a bad body surfaces as a plain error
        audios = data.get("audios") if isinstance(data, dict) else None
        encoded = audios[0] if isinstance(audios, list) and audios else None
        if not encoded:
            raise TextToSpeechProviderError("MODEL_INFERENCE_FAILED", "Sarvam TTS returned no audio.")
        return Synthesis(base64.b64decode(encoded + "=" * (-len(encoded) % 4)), "audio/mpeg", model)


class DhvaaniTts:
    name = "dhvaani"
    logger = logging.getLogger("DhvaaniTtsProvider")

    async def synthesize(self, text: str, language_code: str | None, voice_id: str | None, pace: Any) -> Synthesis:
        settings = get_settings()
        try:
            # The text goes only to the local TTS service; it is never logged or attached to telemetry.
            response = await http_client().post(
                f"{settings.dhvaani_base_url}/synthesize",
                content=json.dumps(
                    {"text": text, "language_code": language_code or "hi-IN"}, ensure_ascii=False, separators=(",", ":")
                ).encode(),
                headers={"Content-Type": "application/json"},
                timeout=settings.voice_tts_timeout_ms / 1000,
            )
            if not response.is_success:
                category = _detail(response).get("category")
                if category not in TTS_CATEGORIES:
                    category = "SERVICE_UNAVAILABLE"
                self.logger.warning("DhVaani TTS failure status=%s category=%s", response.status_code, category)
                raise TextToSpeechProviderError(category, f"DhVaani TTS returned HTTP {response.status_code}.")
            audio = response.content
            if not audio:
                raise TextToSpeechProviderError("MODEL_INFERENCE_FAILED", "DhVaani TTS returned no audio.")
            return Synthesis(
                audio,
                (response.headers.get("content-type") or "").split(";", 1)[0] or "audio/wav",
                response.headers.get("x-vda-tts-model") or "ARTPARK-IISc/DhVaani-0.5",
            )
        except TextToSpeechProviderError:
            raise
        except httpx.TimeoutException:
            self.logger.warning("DhVaani TTS failure category=PROVIDER_TIMEOUT")
            raise TextToSpeechProviderError("PROVIDER_TIMEOUT", "DhVaani TTS timed out.") from None
        except Exception:
            self.logger.warning("DhVaani TTS failure category=SERVICE_UNAVAILABLE")
            raise TextToSpeechProviderError("SERVICE_UNAVAILABLE", "DhVaani TTS is unavailable.") from None
