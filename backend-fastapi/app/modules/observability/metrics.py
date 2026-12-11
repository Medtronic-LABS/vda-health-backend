"""Prometheus metrics, ported from src/observability/metrics.service.ts.

The old service writes the exposition text by hand (not with a Prometheus client library), including placeholder
zero lines and summary formatting with 4 decimals. It is reproduced exactly so dashboards and scrapers see the same
metric names, labels and lines.
"""

from __future__ import annotations

import logging
import re

from app.core.config import get_settings

logger = logging.getLogger("MetricsService")


def _sanitize(value: str | None, fallback: str) -> str:
    if not value or not isinstance(value, str):
        return fallback
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", value)[:32]
    return clean or fallback


def _fixed4(x: float) -> str:
    return f"{x:.4f}"


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else repr(x)


class MetricsService:
    def __init__(self) -> None:
        self.turn: dict[str, int] = {}
        self.safety_withheld: dict[str, int] = {}
        self.ai_requests: dict[str, int] = {}
        self.abdm_requests: dict[str, int] = {}
        self.knowledge_requests: dict[str, int] = {}
        self.document_ingestion: dict[str, int] = {}
        self.knowledge_duration_sum: dict[str, float] = {}
        self.knowledge_duration_count: dict[str, int] = {}
        self.duration_sum: dict[str, float] = {}
        self.duration_count: dict[str, int] = {}

    @staticmethod
    def _enabled() -> bool:
        return get_settings().metrics_enabled

    def record_turn(
        self,
        intent_category: str | None = None,
        response_type: str | None = None,
        safety_status: str | None = None,
        duration_ms: float | None = None,
    ) -> None:
        if not self._enabled():
            return
        key = (
            f'intent="{_sanitize(intent_category, "UNKNOWN")}",response_type="{_sanitize(response_type, "text")}",'
            f'safety_status="{_sanitize(safety_status, "SAFE")}"'
        )
        self.turn[key] = self.turn.get(key, 0) + 1
        if duration_ms is not None and duration_ms >= 0:
            dkey = 'status="success"'
            self.duration_sum[dkey] = self.duration_sum.get(dkey, 0) + duration_ms / 1000
            self.duration_count[dkey] = self.duration_count.get(dkey, 0) + 1

    def record_safety_withheld(self, category: str = "MEDICAL_SAFETY") -> None:
        if not self._enabled():
            return
        key = f'category="{_sanitize(category, "GENERAL")}"'
        self.safety_withheld[key] = self.safety_withheld.get(key, 0) + 1

    def record_ai_request(self, provider_type: str, status: str) -> None:
        if not self._enabled():
            return
        key = f'provider="{_sanitize(provider_type, "DEV")}",status="{status}"'
        self.ai_requests[key] = self.ai_requests.get(key, 0) + 1

    def record_document_ingestion(self, status: str) -> None:
        if not self._enabled():
            return
        key = f'status="{status}"'
        self.document_ingestion[key] = self.document_ingestion.get(key, 0) + 1

    def record_abdm_request(self, provider_type: str, status: str) -> None:
        if not self._enabled():
            return
        key = f'provider="{_sanitize(provider_type, "DEV")}",status="{status}"'
        self.abdm_requests[key] = self.abdm_requests.get(key, 0) + 1

    def record_knowledge_request(
        self,
        intent_category: str | None = None,
        provider_type: str | None = None,
        status: str | None = None,
        duration_ms: float | None = None,
    ) -> None:
        if not self._enabled():
            return
        intent, provider = _sanitize(intent_category, "UNKNOWN"), _sanitize(provider_type, "DEV")
        st = _sanitize(status, "SUCCESS")
        key = f'intent="{intent}",provider="{provider}",status="{st}"'
        self.knowledge_requests[key] = self.knowledge_requests.get(key, 0) + 1
        if duration_ms is not None and duration_ms >= 0:
            dkey = f'provider="{provider}",status="{st}"'
            self.knowledge_duration_sum[dkey] = self.knowledge_duration_sum.get(dkey, 0) + duration_ms / 1000
            self.knowledge_duration_count[dkey] = self.knowledge_duration_count.get(dkey, 0) + 1

    def prometheus_text(self) -> str:
        lines = [
            "# HELP vda_turns_total Total number of conversation turns processed.",
            "# TYPE vda_turns_total counter",
        ]
        if not self.turn:
            lines.append('vda_turns_total{intent="UNKNOWN",response_type="text",safety_status="SAFE"} 0')
        lines += [f"vda_turns_total{{{k}}} {v}" for k, v in self.turn.items()]
        lines += [
            "",
            "# HELP vda_knowledge_requests_total Total knowledge retrieval requests.",
            "# TYPE vda_knowledge_requests_total counter",
        ]
        if not self.knowledge_requests:
            lines.append('vda_knowledge_requests_total{intent="UNKNOWN",provider="DEV",status="SUCCESS"} 0')
        lines += [f"vda_knowledge_requests_total{{{k}}} {v}" for k, v in self.knowledge_requests.items()]
        lines += [
            "",
            "# HELP vda_knowledge_retrieval_duration_seconds Knowledge retrieval duration.",
            "# TYPE vda_knowledge_retrieval_duration_seconds summary",
        ]
        for k, s in self.knowledge_duration_sum.items():
            lines.append(f"vda_knowledge_retrieval_duration_seconds_sum{{{k}}} {_fixed4(s)}")
            lines.append(
                f"vda_knowledge_retrieval_duration_seconds_count{{{k}}} {self.knowledge_duration_count.get(k, 0)}"
            )
        lines += [
            "",
            "# HELP vda_document_ingestion_total Total document ingestion attempts.",
            "# TYPE vda_document_ingestion_total counter",
        ]
        if not self.document_ingestion:
            lines.append('vda_document_ingestion_total{status="processed"} 0')
        lines += [f"vda_document_ingestion_total{{{k}}} {v}" for k, v in self.document_ingestion.items()]
        lines += [
            "",
            "# HELP vda_turn_duration_seconds Total duration of turn processing in seconds.",
            "# TYPE vda_turn_duration_seconds summary",
        ]
        for k, s in self.duration_sum.items():
            lines.append(f"vda_turn_duration_seconds_sum{{{k}}} {_fixed4(s)}")
            lines.append(f"vda_turn_duration_seconds_count{{{k}}} {self.duration_count.get(k, 0)}")
        if not self.duration_sum:
            lines += [
                'vda_turn_duration_seconds_sum{status="success"} 0.0000',
                'vda_turn_duration_seconds_count{status="success"} 0',
            ]
        lines += [
            "",
            "# HELP vda_safety_withheld_total Total turns withheld by safety gate.",
            "# TYPE vda_safety_withheld_total counter",
        ]
        if not self.safety_withheld:
            lines.append('vda_safety_withheld_total{category="GENERAL"} 0')
        lines += [f"vda_safety_withheld_total{{{k}}} {v}" for k, v in self.safety_withheld.items()]
        lines += [
            "",
            "# HELP vda_ai_requests_total Total AI provider requests.",
            "# TYPE vda_ai_requests_total counter",
        ]
        if not self.ai_requests:
            lines.append('vda_ai_requests_total{provider="DEV",status="success"} 0')
        lines += [f"vda_ai_requests_total{{{k}}} {v}" for k, v in self.ai_requests.items()]
        lines += [
            "",
            "# HELP vda_abdm_requests_total Total health record retrieval requests.",
            "# TYPE vda_abdm_requests_total counter",
        ]
        if not self.abdm_requests:
            lines.append('vda_abdm_requests_total{provider="DEV",status="success"} 0')
        lines += [f"vda_abdm_requests_total{{{k}}} {v}" for k, v in self.abdm_requests.items()]
        return "\n".join(lines) + "\n"


metrics = MetricsService()
