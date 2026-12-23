"""The IAiProvider seam. Ported from:
  src/ai/interfaces/ai-provider.interface.ts
  src/ai/providers/gemini/gemini.provider.ts            GeminiProvider.generate / healthCheck (classify: group 6)
  src/ai/providers/development/development-ai.provider.ts DevelopmentAiProvider.generate / healthCheck
  src/ai/ai.module.ts                                    the 'IAiProvider' factory

Gemini is called over REST exactly as the old provider does (same URL, body, retries and key failover), through the
shared client in app.integrations.cassette so parity can replay recorded replies.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.config import get_settings
from app.core.jsjson import js_stringify
from app.integrations.cassette import http_client

logger = logging.getLogger("GeminiProvider")
RETRYABLE_FAILOVER = (401, 403, 408, 429, 500, 502, 503, 504)
RETRYABLE_ATTEMPT = (408, 429, 500, 502, 503, 504)


@dataclass
class GenerateOptions:
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    response_format: str | None = None  # 'json' | 'text'
    json_schema: dict[str, Any] | None = None
    correlation_id: str | None = None
    timeout_ms: int | None = None
    max_retries: int | None = None
    inline_data: list[tuple[str, bytes | str]] = field(default_factory=list)  # (mimeType, data)
    telemetry_label: str | None = None
    thinking_level: str | None = None


@dataclass
class GenerateResult:
    text: str
    provider: str
    model: str
    json: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None


@dataclass
class ProviderHealth:
    status: str  # AVAILABLE | UNAVAILABLE | NOT_CONFIGURED
    details: str | None = None


class AiProvider(Protocol):
    async def generate(self, prompt: str, options: GenerateOptions | None = None) -> GenerateResult: ...

    async def health_check(self) -> ProviderHealth: ...


def _status_from_error(error: BaseException) -> int | None:
    m = re.search(r"status\s+(\d{3})", str(error), re.IGNORECASE)
    return int(m.group(1)) if m else None


def _classify_http_status(status: int | None, provider_status: Any = None) -> str:
    if status == 400:
        return "INVALID_ARGUMENT"
    if status == 401:
        return "AUTHENTICATION"
    if status == 403:
        return "AUTHORIZATION"
    if status == 429:
        return "RATE_LIMITED"
    if status is not None and status >= 500:
        return "PROVIDER_ERROR"
    if isinstance(provider_status, str):
        return provider_status
    return "TRANSPORT_ERROR" if status is None else f"HTTP_{status}"


def parse_structured_json(text: str) -> dict[str, Any] | None:
    """Transport-only normalisation (markdown fences, surrounding prose). Never turns prose into a response."""
    trimmed = re.sub(r"\s*```$", "", re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.IGNORECASE)).strip()
    candidates = [trimmed]
    start, end = trimmed.find("{"), trimmed.rfind("}")
    if start >= 0 and end > start:
        candidates.append(trimmed[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class ProviderError(Exception):
    """An Error whose message carries 'status NNN' when the provider answered with an HTTP error."""


def _finite(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


class GeminiProvider:
    def __init__(self) -> None:
        self.unavailable_until: dict[int, float] = {}

    async def generate(self, prompt: str, options: GenerateOptions | None = None) -> GenerateResult:
        settings = get_settings()
        now_ms = time.time() * 1000
        candidates = [slot for slot in settings.gemini_key_slots if self.unavailable_until.get(slot, 0) <= now_ms]
        if not candidates:
            raise ProviderError("GEMINI_PROVIDER_UNAVAILABLE")
        final: BaseException | None = None
        for attempt, slot in enumerate(candidates):
            try:
                key = settings.gemini_key_for_slot(slot)
                return await self._generate_for_key(prompt, options, key, slot, attempt + 1)
            except Exception as err:  # mirrors the old catch-all
                final = err
                status = _status_from_error(err)
                if status is None or status not in RETRYABLE_FAILOVER:
                    raise
                self.unavailable_until[slot] = time.time() * 1000 + settings.gemini_key_cooldown_seconds * 1000
                logger.warning(
                    "[GeminiTelemetry] provider=gemini keySlot=%s status=%s failover=%s attempt=%s",
                    slot,
                    status,
                    str(attempt < len(candidates) - 1).lower(),
                    attempt + 1,
                )
        raise final or ProviderError("GEMINI_PROVIDER_UNAVAILABLE")

    def _body(self, prompt: str, o: GenerateOptions) -> dict[str, Any]:
        settings = get_settings()
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for mime, data in o.inline_data:
            encoded = base64.b64encode(data).decode() if isinstance(data, bytes) else data
            parts.append({"inlineData": {"mimeType": mime, "data": encoded}})
        body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}]}
        if o.system_prompt:
            body["systemInstruction"] = {"parts": [{"text": o.system_prompt}]}
        generation: dict[str, Any] = {
            "temperature": 0.2 if o.temperature is None else o.temperature,
            "maxOutputTokens": int(o.max_tokens or settings.ai_max_output_length),
        }
        if o.response_format == "json":
            generation["responseMimeType"] = "application/json"
            if o.json_schema:
                generation["responseSchema"] = o.json_schema
        if o.thinking_level:
            generation["thinkingConfig"] = {"thinkingLevel": o.thinking_level}
        body["generationConfig"] = generation
        return body

    async def _generate_for_key(
        self, prompt: str, options: GenerateOptions | None, api_key: str, key_slot: int, failover_attempt: int
    ) -> GenerateResult:
        settings = get_settings()
        o = options or GenerateOptions()
        model = settings.gemini_model
        timeout_ms = int(o.timeout_ms or settings.gemini_timeout_ms)
        max_retries = int(o.max_retries or settings.gemini_max_retries)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = js_stringify(self._body(prompt, o)).encode()
        attempt = 0
        last: BaseException | None = None
        started = time.time()
        while attempt < max_retries:
            attempt += 1
            try:
                try:
                    res = await http_client().post(
                        url,
                        content=payload,
                        headers={"Content-Type": "application/json"},
                        timeout=timeout_ms / 1000,
                    )
                except httpx.TimeoutException:
                    raise ProviderError("This operation was aborted") from None
                except httpx.HTTPError as exc:
                    raise ProviderError("fetch failed") from exc
                if res.status_code < 200 or res.status_code >= 300:
                    try:
                        failure = res.json()
                    except ValueError:
                        failure = {}
                    provider_error = failure.get("error") if isinstance(failure, dict) else None
                    category = _classify_http_status(
                        res.status_code, provider_error.get("status") if isinstance(provider_error, dict) else None
                    )
                    raise ProviderError(f"Gemini API returned status {res.status_code} ({category})")
                data = res.json()
                text_content, finish_reason = "", "UNKNOWN"
                for candidate in data.get("candidates") or []:
                    content = candidate.get("content") if isinstance(candidate, dict) else None
                    parts = (content or {}).get("parts") or [] if isinstance(content, dict) else []
                    candidate_text = "\n".join(
                        p["text"] for p in parts if p.get("thought") is not True and isinstance(p.get("text"), str)
                    )
                    if candidate_text:
                        text_content = candidate_text
                        fr = candidate.get("finishReason")
                        finish_reason = fr if isinstance(fr, str) and fr else "UNKNOWN"
                        break
                json_obj = None
                if o.response_format == "json" and text_content:
                    json_obj = parse_structured_json(text_content)
                    if json_obj is None:
                        logger.warning(
                            "[GeminiTelemetry] provider=gemini keySlot=%s json_parse=false response_chars=%s",
                            key_slot,
                            len(text_content),
                        )
                meta = data.get("usageMetadata") or {}
                reported = any(
                    _finite(meta.get(k)) for k in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
                )
                usage = None
                if reported:
                    usage = {
                        "promptTokens": meta.get("promptTokenCount") or 0,
                        "completionTokens": meta.get("candidatesTokenCount") or 0,
                        "totalTokens": meta.get("totalTokenCount") or 0,
                        "providerReportedTotalTokens": meta.get("totalTokenCount") or 0,
                    }
                    for src, dst in (
                        ("thoughtsTokenCount", "thoughtsTokens"),
                        ("cachedContentTokenCount", "cachedContentTokens"),
                        ("toolUsePromptTokenCount", "toolUsePromptTokens"),
                    ):
                        if _finite(meta.get(src)):
                            usage[dst] = meta[src]
                logger.info(
                    "[GeminiTelemetry] provider=gemini keySlot=%s status=success failover=%s attempts=%s "
                    "duration_ms=%s finish_reason=%s",
                    key_slot,
                    str(failover_attempt > 1).lower(),
                    attempt,
                    int((time.time() - started) * 1000),
                    finish_reason,
                )
                return GenerateResult(text=text_content, json=json_obj, usage=usage, provider="gemini", model=model)
            except Exception as err:  # the old inner catch also sees JSON and network errors
                last = err
                status = _status_from_error(err)
                logger.warning(
                    "[GeminiTelemetry] provider=gemini keySlot=%s status=failed category=%s attempt=%s/%s error=%s",
                    key_slot,
                    _classify_http_status(status),
                    attempt,
                    max_retries,
                    err,
                )
                retryable = status is None or status in RETRYABLE_ATTEMPT
                if attempt < max_retries and retryable:
                    await asyncio.sleep((2**attempt) * 200 / 1000)
                elif not retryable:
                    break
        raise last or ProviderError("Gemini execution failed after retries")

    async def health_check(self) -> ProviderHealth:
        settings = get_settings()
        if not settings.gemini_api_keys:
            return ProviderHealth("NOT_CONFIGURED", "Gemini API key is not configured")
        return ProviderHealth("AVAILABLE", f"Gemini model {settings.gemini_model} is configured")


# ---- DevelopmentAiProvider (offline mode) ----------------------------------------------------------------

_DEV_PRESCRIPTION = {
    "prescriptionDate": "2026-09-14",
    "doctorName": "Dr. R. K. Sharma",
    "facilityName": "Civil Hospital Solan",
    "diagnosis": "Type 2 Diabetes Mellitus & Hypertension",
    "medicines": [
        {
            "rawName": "Tab Metformin 500mg",
            "normalizedName": "Metformin",
            "strength": "500mg",
            "dosage": "1 tablet",
            "dosageForm": "tablet",
            "route": "oral",
            "frequency": "twice daily",
            "timing": "after meals",
            "duration": "30 days",
            "instructions": "Take one tablet twice daily after meals",
            "confidence": "HIGH",
        },
        {
            "rawName": "Tab Telmisartan 40mg",
            "normalizedName": "Telmisartan",
            "strength": "40mg",
            "dosage": "1 tablet",
            "dosageForm": "tablet",
            "route": "oral",
            "frequency": "once daily",
            "timing": "morning",
            "duration": "30 days",
            "instructions": "Take one tablet in the morning after breakfast",
            "confidence": "HIGH",
        },
    ],
    "investigations": [
        {
            "rawName": "HbA1c",
            "normalizedName": "HbA1c",
            "reason": "Diabetes monitoring",
            "instructions": "Fasting not required",
            "confidence": "HIGH",
        }
    ],
    "instructions": ["Low salt and low sugar diet", "Regular physical exercise"],
    "followUp": "After 1 month",
}


def _dev_text(lower: str) -> str:
    def none(t: str) -> bool:
        return "no records" in t or "empty" in t

    hindi = "language: hi" in lower or re.search("[ऀ-ॿ]", lower) is not None
    if hindi:
        if "intent: medication_query" in lower or "दवाई" in lower:
            return (
                "मुझे आपके रिकॉर्ड में वर्तमान दवाओं की जानकारी नहीं मिली।"
                if none(lower)
                else "आपकी वर्तमान दवाओं की सूची आपके रिकॉर्ड के अनुसार उपलब्ध है।"
            )
        if "intent: lab_result_query" in lower or "रिपोर्ट" in lower:
            return (
                "मुझे आपके रिकॉर्ड में हालिया लैब रिपोर्ट की जानकारी नहीं मिली।"
                if none(lower)
                else "आपकी हालिया लैब रिपोर्ट की जानकारी उपलब्ध है।"
            )
        if any(t in lower for t in ("intent: diagnosis_query", "बीमारी", "रोग", "निदान")):
            return (
                "मुझे आपके रिकॉर्ड में किसी बीमारी की जानकारी नहीं मिली।"
                if none(lower)
                else "आपकी बीमारी और नैदानिक रिकॉर्ड की जानकारी उपलब्ध है।"
            )
        if any(t in lower for t in ("intent: allergy_query", "एलर्जी", "एलर्गी", "ऐलर्जी")):
            return (
                "मुझे आपके रिकॉर्ड में किसी एलर्जी की जानकारी नहीं मिली।"
                if none(lower)
                else "आपकी एलर्जी की जानकारी आपके स्वास्थ्य रिकॉर्ड में उपलब्ध है।"
            )
        return "प्रोटोटाइप में बातचीत की प्रक्रिया उपलब्ध है।"
    if "intent: medication_query" in lower:
        return (
            "No active medication records were found in your available health records."
            if none(lower)
            else "Your active medication records are available in your health context."
        )
    if "intent: lab_result_query" in lower:
        return (
            "No recent laboratory reports were found in your available health records."
            if none(lower)
            else "Your lab report results are available in your health context."
        )
    if "intent: diagnosis_query" in lower:
        return (
            "No diagnosis records were found in your health context."
            if none(lower)
            else "Your recorded diagnosis information is available in your health context."
        )
    if "intent: allergy_query" in lower:
        return (
            "No allergy records were found in your health context."
            if none(lower)
            else "Your allergy records are available in your health context."
        )
    return "Conversation processing is available in the prototype."


class DevelopmentAiProvider:
    async def generate(self, prompt: str, options: GenerateOptions | None = None) -> GenerateResult:
        logging.getLogger("DevelopmentAiProvider").info("[DEV_AI] Generate requested promptLength=%s", len(prompt))
        lower = prompt.lower()
        text = _dev_text(lower)
        json_obj = None
        if options and options.response_format == "json":
            if options.telemetry_label == "MULTIMODAL_PRESCRIPTION" or "prescription" in lower:
                json_obj = json.loads(json.dumps(_DEV_PRESCRIPTION))
            else:
                json_obj = {"response": text}
        return GenerateResult(
            text=text,
            json=json_obj,
            usage={"promptTokens": 50, "completionTokens": 30, "totalTokens": 80},
            provider="development",
            model="development-mock-v1",
        )

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth("AVAILABLE", "Development AI provider is active in offline mode")


_gemini = GeminiProvider()
_dev = DevelopmentAiProvider()


def ai_provider() -> AiProvider:
    """'IAiProvider': Gemini when AI_PROVIDER_ENABLED and a key is configured, otherwise the offline provider.
    (Nest builds it once at boot; settings are read once per process here too.)"""
    settings = get_settings()
    return _gemini if settings.ai_provider_enabled and settings.gemini_api_keys else _dev
