"""Normalisation applied to BOTH golden and new responses before comparison.

Each rule replaces a value that is generated fresh on every run, never one that carries behaviour. Do not add a rule
to hide a real difference; list approved differences in expected_differences.yaml instead.
"""

from __future__ import annotations

import re
from typing import Any

RULES: list[tuple[str, re.Pattern[str], str]] = [
    # Database ids and family ids are random UUIDs (uuid_generate_v4).
    ("uuid", re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), "<uuid>"),
    # Access tokens: JWT signed with iat/exp from the clock.
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "<jwt>"),
    # ISO timestamps (createdAt, expiresAt, ...) depend on when the run happened.
    ("iso", re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z"), "<iso>"),
    # Correlation ids are generated per request when the client sends none.
    ("correlation", re.compile(r"vda-<uuid>"), "<correlation>"),
    # Telemetry trace ids: `turn-${Date.now()}-${Math.random().toString(36).substring(2, 7)}`.
    ("trace-turn", re.compile(r"\bturn-\d{13}-[0-9a-z]{1,5}\b"), "<trace-turn>"),
]

# Keys whose values are random by design (server-generated refresh tokens are 43 random base64url chars) or measured
# wall-clock time (uptime, the search's own latencyMs, a chat turn's processing `latency` in ms, a RAG trace's
# retrievalLatencyMs and the dashboard's average of them; two runs of the old backend already differ on these).
RANDOM_KEYS = {
    "refreshToken",
    "uptimeSeconds",
    "latencyMs",
    "latency",
    "retrievalLatencyMs",
    "averageRetrievalLatencyMs",
    # telemetry traces (in-memory tracer): a turn's measured duration and the cost summary's average of them
    "totalLatencyMs",
    "avgLatencyMs",
}


# Worker-facing codes are the first 6 characters of a random row id (prescription id, mobile user id), upper-cased.
RULES.append(("prescription code", re.compile(r"\bRX-[0-9A-F]{6}\b"), "<rx-code>"))
RULES.append(("patient code", re.compile(r"\bPT-[0-9A-F]{6}\b"), "<pt-code>"))

# Follow-up ids hash the event's due date, which moves with the run day.
RULES.append(("follow-up id", re.compile(r"cfu_[0-9a-f]{24}"), "<cfu>"))

# Calendar dates (not timestamps) become offsets from the run day, so a recording made on Monday still matches a
# replay on Tuesday. Only applied when the record carries its run day ("today"). Local date-times
# ("2026-12-08T09:00:00") keep their time; full ISO timestamps were already replaced by <iso> above.
_DATE = re.compile(r"(?<![0-9])([0-9]{4}-[0-9]{2}-[0-9]{2})(?![0-9])")


def _relative(text: str, today: str | None) -> str:
    if not today:
        return text
    from datetime import date

    base = date.fromisoformat(today)

    def repl(m: re.Match[str]) -> str:
        try:
            delta = (date.fromisoformat(m.group(1)) - base).days
        except ValueError:
            return m.group(1)
        return f"<today{delta:+d}>" if abs(delta) <= 400 else m.group(1)

    return _DATE.sub(repl, text)


def normalise(value: Any, today: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            k: (
                "<random>"
                if k in RANDOM_KEYS and isinstance(v, str | int | float) and not str(v).startswith("parity")
                else normalise(v, today)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [normalise(v, today) for v in value]
    if isinstance(value, str):
        for _, rx, repl in RULES:
            value = rx.sub(repl, value)
        return _relative(value, today)
    return value
