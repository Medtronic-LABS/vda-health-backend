"""Settings, ported from src/configuration/configuration.service.ts and env.validation.ts.

Reproduces how NestJS resolves a setting, because several defaults depend on it:

1. `.env` is read, but real environment variables win (as @nestjs/config does).
2. Variables declared in `EnvironmentVariables` (env.validation.ts) take that class's default when unset.
   Numeric ones (`@Type(() => Number)`) are converted with JavaScript `Number()`; everything else stays a string.
   Boolean flags are NOT converted: `"false"` stays the string "false" and an unset flag is the boolean default.
3. Each getter then applies the same `|| default` / `Number(x) || default` / `String(x).toLowerCase() === 'true'`
   logic as the TypeScript getter. Example: VOICE_STT_FALLBACK_ENABLED is true when unset (class default) but
   false when set to an empty string.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import os
from functools import cached_property
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

# name -> (default, numeric). Mirrors class EnvironmentVariables in env.validation.ts.
_ENV_CLASS: dict[str, tuple[Any, bool]] = {
    "NODE_ENV": ("development", False),
    "PORT": (3000, True),
    "API_PREFIX": ("/api/v1", False),
    "DB_HOST": (None, False),
    "DB_PORT": (None, True),
    "DB_USERNAME": (None, False),
    "DB_PASSWORD": (None, False),
    "DB_DATABASE": (None, False),
    "DB_POOL_SIZE": (10, True),
    "DB_CONNECTION_TIMEOUT_MS": (5000, True),
    "REDIS_HOST": (None, False),
    "REDIS_PORT": (None, True),
    "REDIS_PASSWORD": (None, False),
    "ABDM_ENABLED": (False, False),
    "ABDM_BASE_URL": ("https://dev.abdm.gov.in", False),
    "ABDM_CLIENT_ID": (None, False),
    "ABDM_CLIENT_SECRET": (None, False),
    "ABDM_HIU_ID": (None, False),
    "ABDM_X_CM_ID": ("sbx", False),
    "ABDM_CALLBACK_URL": ("http://localhost:3000", False),
    "ABDM_TIMEOUT_MS": (10000, True),
    "ABDM_MAX_RETRIES": (2, True),
    "SARVAM_API_KEY": (None, False),
    "SARVAM_BASE_URL": ("https://api.sarvam.ai", False),
    "SARVAM_LLM_MODEL": ("sarvam-llm-v1", False),
    "SARVAM_MODEL": ("mayura:v1", False),
    "SARVAM_TRANSLATION_MODEL": ("sarvam-translate-v1", False),
    "SARVAM_SAARAS_STT_MODEL": ("saaras:v3", False),
    "SARVAM_BULBUL_TTS_MODEL": ("bulbul:v3", False),
    "SARVAM_ENABLED": (False, False),
    "SARVAM_TIMEOUT_MS": (10000, True),
    "SARVAM_MAX_RETRIES": (2, True),
    "VOICE_STT_PROVIDER": ("sravaani", False),
    "VOICE_STT_FALLBACK_PROVIDER": ("sarvam", False),
    "VOICE_STT_FALLBACK_ENABLED": (True, False),
    "SRAVAANI_BASE_URL": ("http://127.0.0.1:8001", False),
    "VOICE_STT_TIMEOUT_MS": (20000, True),
    "VOICE_TTS_PROVIDER": ("dhvaani", False),
    "VOICE_TTS_FALLBACK_PROVIDER": ("sarvam", False),
    "VOICE_TTS_FALLBACK_ENABLED": (True, False),
    "DHVAANI_BASE_URL": ("http://127.0.0.1:8002", False),
    "VOICE_TTS_TIMEOUT_MS": (120000, True),
    "GEMINI_API_KEY": (None, False),
    "GEMINI_API_KEY_1": (None, False),
    "GEMINI_API_KEY_2": (None, False),
    "GEMINI_API_KEY_3": (None, False),
    "GEMINI_API_KEY_4": (None, False),
    "GEMINI_MODEL_ID": ("gemini-3.5-flash", False),
    "GEMINI_MODEL": ("gemini-3.5-flash", False),
    "AI_PROVIDER_ENABLED": (False, False),
    "GEMINI_TIMEOUT_MS": (10000, True),
    "GEMINI_MAX_RETRIES": (2, True),
    "GEMINI_KEY_COOLDOWN_SECONDS": (60, True),
    "AI_MAX_INPUT_LENGTH": (2000, True),
    "AI_MAX_OUTPUT_LENGTH": (2000, True),
    "CLINICIAN_LEASE_TTL_SECONDS": (300, True),
    "RAGAS_THRESHOLD_FAITHFULNESS": (0.9, True),
    "RAGAS_THRESHOLD_ANSWER_RELEVANCY": (0.85, True),
    "RAGAS_THRESHOLD_CONTEXT_RECALL": (0.85, True),
    "RAGAS_THRESHOLD_CONTEXT_PRECISION": (0.8, True),
    "RAGAS_THRESHOLD_ESCALATION_RECALL": (0.98, True),
    "X_CORRELATION_ID_HEADER": ("x-correlation-id", False),
    "DEV_AUTH_ENABLED": (False, False),
    "DEV_AUTH_PARTNER_ID": (None, False),
    "DEV_AUTH_TENANT_ID": (None, False),
    "DEV_AUTH_EXTERNAL_ID": (None, False),
    "DEV_AUTH_SUBJECT_ABHA_REF": (None, False),
    "DEV_AUTH_TOKEN": (None, False),
    "DEV_AUTH_CONTEXT_COMPLETENESS": (None, False),
    "MOBILE_AUTH_JWT_SECRET": (None, False),
    "MOBILE_AUTH_TOKEN_TTL_SECONDS": (900, True),
    "MOBILE_AUTH_TENANT_ID": (None, False),
    "MOBILE_AUTH_MAX_REQUESTS": (10, True),
    "LOCAL_PATIENT_SUMMARY_PATH": (None, False),
    "LOCAL_PATIENT_BUNDLES_PATH": (None, False),
    "AUDIT_HMAC_KEY_ID": (None, False),
    "AUDIT_HMAC_SECRET": (None, False),
    "IDEMPOTENCY_WAIT_TIMEOUT_MS": (3000, True),
    "SESSION_EXPIRED_HTTP_STATUS": (410, True),
    "LANGCHAIN_TRACING_V2": (False, False),
    "LANGCHAIN_API_KEY": (None, False),
    "LANGCHAIN_PROJECT": ("vda-health-backend", False),
    "LANGCHAIN_ENDPOINT": ("https://api.smith.langchain.com", False),
    "LANGSMITH_TRACING": (False, False),
    "LANGSMITH_API_KEY": (None, False),
    "LANGSMITH_PROJECT": (None, False),
}
_REQUIRED = ("DB_HOST", "DB_PORT", "DB_USERNAME", "DB_PASSWORD", "DB_DATABASE", "REDIS_HOST", "REDIS_PORT")


def js_number(value: Any) -> float:
    """JavaScript Number(value) for the inputs config can hold (strings, numbers, booleans, None)."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    text = str(value).strip()
    if text == "":
        return 0.0
    try:
        if text.lower().startswith(("0x", "0o", "0b")):
            return float(int(text, 0))
        if text in ("Infinity", "+Infinity"):
            return math.inf
        if text == "-Infinity":
            return -math.inf
        if not any(c.isdigit() for c in text) or text.lower() in ("inf", "nan", "infinity"):
            return math.nan
        return float(text)
    except ValueError:
        return math.nan


def _num_or(value: Any, default: float) -> float:
    """`Number(value) || default` (0 and NaN fall back)."""
    n = js_number(value)
    return default if (n == 0 or math.isnan(n)) else n


def _int_or(value: Any, default: int) -> int:
    n = _num_or(value, default)
    return int(n) if float(n).is_integer() else n  # type: ignore[return-value]


def _truthy_or(value: Any, default: Any) -> Any:
    """`value || default` with JavaScript truthiness."""
    if (
        value is None
        or value is False
        or value == ""
        or (isinstance(value, int | float) and not isinstance(value, bool) and (value == 0 or math.isnan(value)))
    ):
        return default
    return value


class ConfigError(RuntimeError):
    pass


class Settings:
    """One instance per process. Getter names follow configuration.service.ts in snake_case."""

    def __init__(self, env_file: str | Path | None = None, environ: dict[str, str] | None = None) -> None:
        env_file = env_file or os.environ.get("VDA_ENV_FILE", ".env")
        file_values = (
            {k: v for k, v in dotenv_values(env_file).items() if v is not None} if Path(env_file).exists() else {}
        )
        process_env = dict(os.environ if environ is None else environ)
        # process.env wins over .env (NestJS ConfigModule default)
        self._process: dict[str, str] = {**file_values, **process_env}
        self._validated: dict[str, Any] = {}
        for name, (default, numeric) in _ENV_CLASS.items():
            if name in self._process:
                raw: Any = self._process[name]
                if numeric:
                    raw = js_number(raw)
                    if math.isnan(raw):
                        raise ConfigError(f"{name} must be a number conforming to the specified constraints")
                    raw = int(raw) if float(raw).is_integer() else raw
                self._validated[name] = raw
            elif default is not None:
                self._validated[name] = default
        missing = [n for n in _REQUIRED if n not in self._validated]
        if missing:
            raise ConfigError(f"Missing required environment variables: {', '.join(missing)}")

    # ---- ConfigService.get ----------------------------------------------------------------------
    def get(self, name: str, default: Any = None) -> Any:
        if name in self._validated:
            return self._validated[name]
        if name in self._process:
            return self._process[name]
        return default

    def _bool(self, name: str, default: bool = False) -> bool:
        value = self.get(name)
        if value is None:
            return default
        return js_string(value).lower() == "true"

    def _bool_default_true(self, name: str) -> bool:
        value = self.get(name)
        if value is None:
            return True
        return js_string(value).lower() != "false"

    # ---- server ---------------------------------------------------------------------------------
    @property
    def port(self) -> int:
        return int(self.get("PORT", 3000))

    @property
    def node_env(self) -> str:
        return str(self.get("NODE_ENV", "development"))

    @property
    def api_prefix(self) -> str:
        return str(self.get("API_PREFIX", "/api/v1"))

    # ---- database / redis -----------------------------------------------------------------------
    @property
    def db_host(self) -> str:
        return str(self.get("DB_HOST"))

    @property
    def db_port(self) -> int:
        return int(self.get("DB_PORT"))

    @property
    def db_username(self) -> str:
        return str(self.get("DB_USERNAME"))

    @property
    def db_password(self) -> str:
        return str(self.get("DB_PASSWORD"))

    @property
    def db_database(self) -> str:
        return str(self.get("DB_DATABASE"))

    @property
    def database_ssl(self) -> bool:
        """database.config.ts / data-source.ts: `process.env.DATABASE_SSL === 'true'` (exact, case-sensitive)."""
        return bool(self.get("DATABASE_SSL") == "true")

    @property
    def db_pool_size(self) -> int:
        return int(self.get("DB_POOL_SIZE", 10))

    @property
    def db_connection_timeout_ms(self) -> int:
        return int(self.get("DB_CONNECTION_TIMEOUT_MS", 5000))

    @property
    def redis_host(self) -> str:
        return str(self.get("REDIS_HOST"))

    @property
    def redis_port(self) -> int:
        return int(self.get("REDIS_PORT"))

    @property
    def redis_password(self) -> str | None:
        v = self.get("REDIS_PASSWORD")
        return None if v is None else str(v)

    # ---- ABDM -----------------------------------------------------------------------------------
    @property
    def abdm_enabled(self) -> bool:
        return self._bool("ABDM_ENABLED")

    @property
    def abdm_base_url(self) -> str | None:
        return self.get("ABDM_BASE_URL")  # type: ignore[no-any-return]

    @property
    def abdm_client_id(self) -> str | None:
        return self.get("ABDM_CLIENT_ID")  # type: ignore[no-any-return]

    @property
    def abdm_client_secret(self) -> str | None:
        return self.get("ABDM_CLIENT_SECRET")  # type: ignore[no-any-return]

    @property
    def abdm_hiu_id(self) -> str | None:
        return self.get("ABDM_HIU_ID")  # type: ignore[no-any-return]

    @property
    def abdm_x_cm_id(self) -> str:
        return str(_truthy_or(self.get("ABDM_X_CM_ID"), "sbx"))

    @property
    def abdm_callback_url(self) -> str:
        return str(_truthy_or(self.get("ABDM_CALLBACK_URL"), "http://localhost:3000"))

    @property
    def abdm_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("ABDM_TIMEOUT_MS"), 10000))

    @property
    def abdm_max_retries(self) -> int:
        return int(_truthy_or(self.get("ABDM_MAX_RETRIES"), 2))

    # ---- Sarvam / voice -------------------------------------------------------------------------
    @property
    def sarvam_api_key(self) -> str | None:
        return self.get("SARVAM_API_KEY")  # type: ignore[no-any-return]

    @property
    def sarvam_base_url(self) -> str:
        return str(_truthy_or(self.get("SARVAM_BASE_URL"), "https://api.sarvam.ai"))

    @property
    def sarvam_llm_model(self) -> str:
        return str(_truthy_or(self.get("SARVAM_MODEL"), _truthy_or(self.get("SARVAM_TRANSLATION_MODEL"), "mayura:v1")))

    @property
    def sarvam_model(self) -> str:
        return self.sarvam_llm_model

    @property
    def sarvam_translation_model(self) -> str:
        return str(_truthy_or(self.get("SARVAM_TRANSLATION_MODEL"), "mayura:v1"))

    @property
    def sarvam_saaras_stt_model(self) -> str:
        return str(_truthy_or(self.get("SARVAM_SAARAS_STT_MODEL"), "saaras:v3"))

    @property
    def sarvam_bulbul_tts_model(self) -> str:
        return str(_truthy_or(self.get("SARVAM_BULBUL_TTS_MODEL"), "bulbul:v3"))

    @property
    def sarvam_enabled(self) -> bool:
        return self._bool("SARVAM_ENABLED")

    @property
    def sarvam_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("SARVAM_TIMEOUT_MS"), 10000))

    @property
    def sarvam_max_retries(self) -> int:
        return int(_truthy_or(self.get("SARVAM_MAX_RETRIES"), 2))

    @property
    def voice_stt_provider(self) -> str:
        return str(_truthy_or(self.get("VOICE_STT_PROVIDER"), "sravaani"))

    @property
    def voice_stt_fallback_provider(self) -> str:
        return str(_truthy_or(self.get("VOICE_STT_FALLBACK_PROVIDER"), "sarvam"))

    @property
    def voice_stt_fallback_enabled(self) -> bool:
        return self._bool("VOICE_STT_FALLBACK_ENABLED")

    @property
    def sravaani_base_url(self) -> str:
        return str(_truthy_or(self.get("SRAVAANI_BASE_URL"), "http://127.0.0.1:8001")).rstrip("/")

    @property
    def voice_stt_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("VOICE_STT_TIMEOUT_MS"), 20000))

    @property
    def voice_tts_provider(self) -> str:
        return str(_truthy_or(self.get("VOICE_TTS_PROVIDER"), "dhvaani"))

    @property
    def voice_tts_fallback_provider(self) -> str:
        return str(_truthy_or(self.get("VOICE_TTS_FALLBACK_PROVIDER"), "sarvam"))

    @property
    def voice_tts_fallback_enabled(self) -> bool:
        return self._bool("VOICE_TTS_FALLBACK_ENABLED")

    @property
    def dhvaani_base_url(self) -> str:
        return str(_truthy_or(self.get("DHVAANI_BASE_URL"), "http://127.0.0.1:8002")).rstrip("/")

    @property
    def voice_tts_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("VOICE_TTS_TIMEOUT_MS"), 120000))

    # ---- Gemini / AI ----------------------------------------------------------------------------
    @property
    def gemini_api_keys(self) -> list[tuple[int, str]]:
        numbered = [(slot, (js_string(self.get(f"GEMINI_API_KEY_{slot}") or "")).strip()) for slot in (1, 2, 3, 4)]
        numbered = [(s, k) for s, k in numbered if k]
        if numbered:
            return numbered
        single = js_string(self.get("GEMINI_API_KEY") or "").strip()
        return [(1, single)] if single else []

    @property
    def gemini_key_slots(self) -> list[int]:
        """The slot numbers (1-4) of the configured keys, the same as in gemini_api_keys, built without the keys.
        Logs show the slot, so keeping it apart from the key values keeps keys out of anything that is logged."""
        numbered = [slot for slot in (1, 2, 3, 4) if js_string(self.get(f"GEMINI_API_KEY_{slot}") or "").strip()]
        if numbered:
            return numbered
        return [1] if js_string(self.get("GEMINI_API_KEY") or "").strip() else []

    def gemini_key_for_slot(self, slot: int) -> str:
        return dict(self.gemini_api_keys)[slot]

    @property
    def gemini_api_key(self) -> str | None:
        keys = self.gemini_api_keys
        return keys[0][1] if keys else None

    @property
    def gemini_model_id(self) -> str:
        return str(_truthy_or(self.get("GEMINI_MODEL"), _truthy_or(self.get("GEMINI_MODEL_ID"), "gemini-3.5-flash")))

    @property
    def gemini_model(self) -> str:
        return self.gemini_model_id

    @property
    def ai_provider_enabled(self) -> bool:
        return self._bool("AI_PROVIDER_ENABLED")

    @property
    def directions_gemini_enabled(self) -> bool:
        """Not in the NestJS backend: lets the directions agent ask Gemini (app/modules/directions). Off by default."""
        return self._bool("DIRECTIONS_GEMINI_ENABLED")

    @property
    def directions_gate_file(self) -> str | None:
        """Not in the NestJS backend: where health workers' gate readings are written (app/modules/directions/gates.py).
        Unset: saving a gate is off."""
        v = js_string(self.get("DIRECTIONS_GATE_FILE") or "").strip()
        return v or None

    @property
    def directions_landmark_file(self) -> str | None:
        """Where landmarks said at a gate are written ("बस अड्डे के सामने"): DIRECTIONS_LANDMARK_FILE, else
        landmarks_app.csv next to the gate file. Unset with no gate file: off."""
        v = js_string(self.get("DIRECTIONS_LANDMARK_FILE") or "").strip()
        gate = self.directions_gate_file
        return v or (str(Path(gate).with_name("landmarks_app.csv")) if gate else None)

    @property
    def directions_gate_savers(self) -> set[str]:
        """App logins (mobile user ids, comma-separated) that may save gates besides health workers: a pilot field
        team."""
        return {v.strip() for v in js_string(self.get("DIRECTIONS_GATE_SAVERS") or "").split(",") if v.strip()}

    @property
    def gemini_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("GEMINI_TIMEOUT_MS"), 10000))

    @property
    def gemini_max_retries(self) -> int:
        return int(_truthy_or(self.get("GEMINI_MAX_RETRIES"), 2))

    @property
    def gemini_key_cooldown_seconds(self) -> int:
        return _int_or(self.get("GEMINI_KEY_COOLDOWN_SECONDS"), 60)

    @property
    def medication_adherence_cooldown_minutes(self) -> int:
        return _int_or(self.get("MEDICATION_ADHERENCE_COOLDOWN_MINUTES"), 240)

    @property
    def ai_max_input_length(self) -> int:
        return int(_truthy_or(self.get("AI_MAX_INPUT_LENGTH"), 2000))

    @property
    def ai_max_output_length(self) -> int:
        return int(_truthy_or(self.get("AI_MAX_OUTPUT_LENGTH"), 2000))

    @property
    def clinician_lease_ttl_seconds(self) -> int:
        return int(_truthy_or(self.get("CLINICIAN_LEASE_TTL_SECONDS"), 300))

    @property
    def ragas_threshold_faithfulness(self) -> float:
        return float(_truthy_or(self.get("RAGAS_THRESHOLD_FAITHFULNESS"), 0.9))

    @property
    def ragas_threshold_answer_relevancy(self) -> float:
        return float(_truthy_or(self.get("RAGAS_THRESHOLD_ANSWER_RELEVANCY"), 0.85))

    @property
    def ragas_threshold_context_recall(self) -> float:
        return float(_truthy_or(self.get("RAGAS_THRESHOLD_CONTEXT_RECALL"), 0.85))

    @property
    def ragas_threshold_context_precision(self) -> float:
        return float(_truthy_or(self.get("RAGAS_THRESHOLD_CONTEXT_PRECISION"), 0.8))

    @property
    def ragas_threshold_escalation_recall(self) -> float:
        return float(_truthy_or(self.get("RAGAS_THRESHOLD_ESCALATION_RECALL"), 0.98))

    @property
    def x_correlation_id_header(self) -> str:
        return str(_truthy_or(self.get("X_CORRELATION_ID_HEADER"), "x-correlation-id"))

    # ---- dev auth / mobile auth -----------------------------------------------------------------
    @property
    def dev_auth_enabled(self) -> bool:
        return self._bool("DEV_AUTH_ENABLED")

    @property
    def dev_auth_partner_id(self) -> str | None:
        return self.get("DEV_AUTH_PARTNER_ID")  # type: ignore[no-any-return]

    @property
    def dev_auth_tenant_id(self) -> str | None:
        return self.get("DEV_AUTH_TENANT_ID")  # type: ignore[no-any-return]

    @property
    def dev_auth_external_id(self) -> str | None:
        return self.get("DEV_AUTH_EXTERNAL_ID")  # type: ignore[no-any-return]

    @property
    def dev_auth_subject_abha_ref(self) -> str | None:
        return self.get("DEV_AUTH_SUBJECT_ABHA_REF")  # type: ignore[no-any-return]

    @property
    def dev_auth_token(self) -> str | None:
        return self.get("DEV_AUTH_TOKEN")  # type: ignore[no-any-return]

    @property
    def dev_auth_worker_role(self) -> str | None:
        role = self.get("DEV_AUTH_WORKER_ROLE")
        role = js_string(role).strip().upper() if role is not None else None
        return role if role in ("ASHA", "ANM", "CHO") else None

    @cached_property
    def mobile_auth_jwt_secret(self) -> str:
        configured = js_string(self.get("MOBILE_AUTH_JWT_SECRET") or "").strip()
        if configured:
            return configured
        audit_secret = js_string(self.audit_hmac_secret or "").strip()
        if not audit_secret:
            raise ConfigError("MOBILE_AUTH_JWT_SECRET is required.")
        return hmac.new(audit_secret.encode(), b"vda-mobile-auth-jwt-v1", hashlib.sha256).hexdigest()

    @property
    def mobile_auth_token_ttl_seconds(self) -> int:
        return _int_or(self.get("MOBILE_AUTH_TOKEN_TTL_SECONDS"), 900)

    @property
    def mobile_auth_tenant_id(self) -> str:
        configured = js_string(self.get("MOBILE_AUTH_TENANT_ID") or "").strip()
        return configured or self.dev_auth_tenant_id or "00000000-0000-0000-0000-000000000000"

    @property
    def mobile_auth_max_requests(self) -> int:
        return _int_or(self.get("MOBILE_AUTH_MAX_REQUESTS"), 10)

    @property
    def dev_auth_context_completeness(self) -> str | None:
        return self.get("DEV_AUTH_CONTEXT_COMPLETENESS")  # type: ignore[no-any-return]

    @property
    def local_patient_summary_path(self) -> str | None:
        v = js_string(self.get("LOCAL_PATIENT_SUMMARY_PATH") or "").strip()
        return v or None

    @property
    def local_patient_bundles_path(self) -> str | None:
        v = js_string(self.get("LOCAL_PATIENT_BUNDLES_PATH") or "").strip()
        return v or None

    @property
    def context_completeness(self) -> str:
        return str(_truthy_or(self.dev_auth_context_completeness, "COMPLETE"))

    @property
    def audit_hmac_key_id(self) -> str | None:
        return self.get("AUDIT_HMAC_KEY_ID")  # type: ignore[no-any-return]

    @property
    def audit_hmac_secret(self) -> str | None:
        return self.get("AUDIT_HMAC_SECRET")  # type: ignore[no-any-return]

    @property
    def idempotency_wait_timeout_ms(self) -> int:
        return int(_truthy_or(self.get("IDEMPOTENCY_WAIT_TIMEOUT_MS"), 3000))

    @property
    def idempotency_ttl_seconds(self) -> int:
        """Read straight from process.env in the interceptor: parseInt(IDEMPOTENCY_TTL_SECONDS || '86400')."""
        raw = self._process.get("IDEMPOTENCY_TTL_SECONDS") or "86400"
        digits = ""
        for ch in raw.strip():
            if ch.isdigit() or (not digits and ch in "+-"):
                digits += ch
            else:
                break
        try:
            return int(digits)
        except ValueError:
            return 0

    @property
    def session_expired_http_status(self) -> int:
        return int(_truthy_or(self.get("SESSION_EXPIRED_HTTP_STATUS"), 410))

    # ---- operations -----------------------------------------------------------------------------
    @property
    def metrics_enabled(self) -> bool:
        return self._bool_default_true("METRICS_ENABLED")

    @property
    def rate_limit_enabled(self) -> bool:
        return self._bool_default_true("RATE_LIMIT_ENABLED")

    @property
    def rate_limit_fail_open(self) -> bool:
        return self._bool_default_true("RATE_LIMIT_FAIL_OPEN")

    @property
    def rate_limit_tenant_max_requests(self) -> int:
        return _int_or(self.get("RATE_LIMIT_TENANT_MAX_REQUESTS"), 100)

    @property
    def rate_limit_session_max_requests(self) -> int:
        return _int_or(self.get("RATE_LIMIT_SESSION_MAX_REQUESTS"), 20)

    @property
    def rate_limit_window_seconds(self) -> int:
        return _int_or(self.get("RATE_LIMIT_WINDOW_SECONDS"), 60)

    @property
    def health_cache_ttl_ms(self) -> int:
        return _int_or(self.get("HEALTH_CACHE_TTL_MS"), 2000)

    @property
    def audit_export_enabled(self) -> bool:
        return self._bool_default_true("AUDIT_EXPORT_ENABLED")

    @property
    def audit_export_interval_ms(self) -> int:
        return _int_or(self.get("AUDIT_EXPORT_INTERVAL_MS"), 5000)

    @property
    def audit_export_batch_size(self) -> int:
        return _int_or(self.get("AUDIT_EXPORT_BATCH_SIZE"), 50)

    @property
    def audit_export_max_retries(self) -> int:
        return _int_or(self.get("AUDIT_EXPORT_MAX_RETRIES"), 3)

    # ---- knowledge ------------------------------------------------------------------------------
    @property
    def knowledge_rag_enabled(self) -> bool:
        value = self.get("KNOWLEDGE_RAG_ENABLED")
        if value is None:
            return True
        return js_string(value).lower() == "true"

    @property
    def knowledge_embedding_provider(self) -> str:
        return str(_truthy_or(self.get("KNOWLEDGE_EMBEDDING_PROVIDER"), "local"))

    @property
    def knowledge_embedding_model(self) -> str:
        return str(_truthy_or(self.get("KNOWLEDGE_EMBEDDING_MODEL"), "all-MiniLM-L6-v2"))

    @property
    def knowledge_embedding_dimension(self) -> int:
        return _int_or(self.get("KNOWLEDGE_EMBEDDING_DIMENSION"), 384)

    @property
    def knowledge_max_results(self) -> int:
        return _int_or(self.get("KNOWLEDGE_MAX_RESULTS"), 5)

    @property
    def knowledge_max_chunk_length(self) -> int:
        return _int_or(self.get("KNOWLEDGE_MAX_CHUNK_LENGTH"), 1200)

    @property
    def knowledge_min_relevance_score(self) -> float:
        return _num_or(self.get("KNOWLEDGE_MIN_RELEVANCE_SCORE"), 0.7)

    @property
    def knowledge_max_context_length(self) -> int:
        return _int_or(self.get("KNOWLEDGE_MAX_CONTEXT_LENGTH"), 5000)

    # ---- tracing --------------------------------------------------------------------------------
    @property
    def langsmith_api_key(self) -> str | None:
        return _truthy_or(self.get("LANGCHAIN_API_KEY"), self.get("LANGSMITH_API_KEY"))  # type: ignore[no-any-return]

    @property
    def langsmith_enabled(self) -> bool:
        return self._bool("LANGCHAIN_TRACING_V2") or self._bool("LANGSMITH_TRACING") or bool(self.langsmith_api_key)

    @property
    def langsmith_project(self) -> str:
        return str(
            _truthy_or(self.get("LANGCHAIN_PROJECT"), _truthy_or(self.get("LANGSMITH_PROJECT"), "vda-health-backend"))
        )

    @property
    def langsmith_endpoint(self) -> str:
        return str(_truthy_or(self.get("LANGCHAIN_ENDPOINT"), "https://api.smith.langchain.com"))


def js_string(value: Any) -> str:
    """JavaScript String(value) for config values."""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "undefined"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings(settings: Settings | None = None) -> None:
    """Tests only."""
    global _settings
    _settings = settings
