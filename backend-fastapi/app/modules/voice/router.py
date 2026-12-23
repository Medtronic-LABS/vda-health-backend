"""src/voice/voice.controller.ts: POST /voice/stt, POST /voice/tts (AuthGuard)."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.core.body import read_body
from app.core.db import get_db
from app.core.errors import bad_request
from app.core.jsjson import JSONResponseJS
from app.core.security.identity import HostIdentity, require_identity
from app.core.upload import read_upload
from app.core.validation import js_number, validate_body
from app.modules.audit.service import log_event
from app.modules.observability.tracer import TurnTraceContext, tracer
from app.modules.voice import service
from app.modules.voice.dto import VoiceTtsDto

router = APIRouter()
STT_MAX_BYTES = 10 * 1024 * 1024


def _requested_provider(value: Any) -> str | None:
    return value if value in ("sravaani", "sarvam") else None


def _audio_duration(value: Any) -> int | None:
    """Number(value), kept when finite and within 0..10 minutes, then Math.round."""
    duration = js_number(value) if value is not None else math.nan
    finite = isinstance(duration, int | float) and not isinstance(duration, bool) and math.isfinite(duration)
    return math.floor(duration + 0.5) if finite and 0 <= duration <= 10 * 60 * 1000 else None


async def _start_trace(identity: HostIdentity, correlation_id: str, language: Any, operation: str) -> TurnTraceContext:
    return await tracer().start_turn(
        session_id=f"voice:{correlation_id}",
        correlation_id=correlation_id,
        input_text=f"[{operation} content redacted]",
        language=language if isinstance(language, str) else None,
        tenant_id=identity.tenant_id,
        external_id=identity.external_id,
    )


async def _end_trace(trace: TurnTraceContext, operation: str, safety_status: str) -> None:
    await tracer().end_turn(
        trace,
        {
            "responseType": operation,
            "content": {"summary": f"[{operation} content redacted]"},
            "intent": operation,
            "selectedAgent": "voice-service",
            "safetyStatus": safety_status,
        },
    )


async def _audit(
    db: AsyncSession, identity: HostIdentity, correlation_id: str, action: str, language: Any, ok: bool, provider: str
) -> None:
    await log_event(
        db,
        tenant_id=identity.tenant_id,
        subject_abha_ref=identity.subject_abha_ref or identity.external_id,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action=action,
        entity_name="voice_request",
        details={"language": language or "unknown", "provider": provider, "success": ok},
    )


@router.post("/voice/stt", status_code=201)
async def stt(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponseJS:
    identity = await require_identity(request)
    fields, audio = await read_upload(request, field="audio", max_bytes=STT_MAX_BYTES)
    if audio is None or not audio.buffer or not audio.mimetype.startswith("audio/"):
        raise bad_request("A non-empty audio recording is required.")
    language = fields.get("language_code")
    correlation_id = getattr(request.state, "correlation_id", None) or "voice-stt"
    requested = _requested_provider(fields.get("provider"))
    primary = service.stt_primary_provider(requested)
    duration = _audio_duration(fields.get("duration_ms"))
    trace = await _start_trace(identity, correlation_id, language, "speech_to_text")
    result: dict[str, Any] | None = None
    try:

        async def run() -> dict[str, Any]:
            nonlocal result
            result = await service.transcribe(audio.buffer, audio.mimetype, language, requested)
            step: dict[str, Any] = {
                "provider": result["provider"],
                "model": result["model"],
                "primaryProvider": result["primaryProvider"],
                "fallbackUsed": result["fallbackUsed"],
            }
            if "fallbackReason" in result:
                step["fallbackReason"] = result["fallbackReason"]
            if "detectedLanguage" in result:
                step["detectedLanguage"] = result["detectedLanguage"]
            if duration is not None:
                step["audioDurationMs"] = duration
            return {**step, "successCategory": "SUCCESS", "transcript": "[redacted]"}

        await tracer().trace_step(
            trace,
            {
                "name": "speech_to_text",
                "runType": "tool",
                "provider": primary,
                "model": "ARTPARK-IISc/SraVaani-0.5-live" if primary == "sravaani" else "saaras:v3",
                "inputs": {"audio": "[redacted]"},
                "metadata": {
                    "language": language or "unspecified",
                    "audioDurationMs": duration,
                    "primaryProvider": primary,
                },
                "necessity": "NECESSARY",
                "necessityReason": "Transcribes patient-recorded audio before the existing text turn flow.",
            },
            run,
        )
        if result is None:
            raise RuntimeError("Voice transcription returned no result.")
        await _audit(db, identity, correlation_id, "voice_stt", language, True, result["provider"])
        await _end_trace(trace, "speech_to_text", "SAFE")
        return JSONResponseJS(result, 201)
    except Exception:
        await _audit(db, identity, correlation_id, "voice_stt", language, False, primary)
        await _end_trace(trace, "speech_to_text", "ERROR")
        raise


@router.post("/voice/tts", status_code=201)
async def tts(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    identity = await require_identity(request)
    body = validate_body(VoiceTtsDto, await read_body(request))
    language = body["language_code"]
    correlation_id = getattr(request.state, "correlation_id", None) or "voice-tts"
    trace = await _start_trace(identity, correlation_id, language, "text_to_speech")
    primary = service.tts_primary_provider()
    result: dict[str, Any] | None = None
    try:

        async def run() -> dict[str, Any]:
            nonlocal result
            result = await service.synthesize(body["text"], language, body.get("voice_id"), body.get("pace"))
            step: dict[str, Any] = {
                "provider": result["provider"],
                "model": result["model"],
                "primaryProvider": result["primaryProvider"],
                "fallbackUsed": result["fallbackUsed"],
            }
            if "fallbackReason" in result:
                step["fallbackReason"] = result["fallbackReason"]
            return {
                **step,
                "language": language,
                "costStatus": "NOT_APPLICABLE",
                "audio": "[redacted]",
                "successCategory": "SUCCESS",
            }

        await tracer().trace_step(
            trace,
            {
                "name": "text_to_speech",
                "runType": "tool",
                "provider": primary,
                "model": service.tts_primary_model(),
                "inputs": {"text": "[redacted]"},
                "metadata": {"language": language, "primaryProvider": primary},
                "necessity": "NECESSARY",
                "necessityReason": "Creates accessibility playback from the final patient-facing response.",
            },
            run,
        )
        if result is None:
            raise RuntimeError("Voice synthesis returned no result.")
        await _audit(db, identity, correlation_id, "voice_tts", language, True, result["provider"])
        await _end_trace(trace, "text_to_speech", "SAFE")
        return Response(
            result["audioBuffer"],
            status_code=201,
            headers={"Content-Type": result["mimeType"], "Cache-Control": "no-store"},
        )
    except Exception:
        await _audit(db, identity, correlation_id, "voice_tts", language, False, primary)
        await _end_trace(trace, "text_to_speech", "ERROR")
        raise
