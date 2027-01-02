"""Stage 9: Local structured tracer & clean optional Langfuse hook.

Records per-turn execution traces (retrieval score, model, timings, spans, errors)
to SQLite and structured Python logs, with a non-blocking hook that forwards
traces/events to Langfuse when `LANGFUSE_ENABLED=true` and keys are provided.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import json  # Форматує структуровані JSON-логи у консоль/файл
import logging  # Стандартний модуль логування Python
import time  # Високоточний таймер (perf_counter) для вимірювання затримок у мілісекундах
from datetime import datetime  # Часові мітки в UTC
from typing import Any  # Підказки типів для метаданих
from uuid import uuid4  # Генерація унікальних trace_id

from app.analytics.events import (  # Моделі трас і фільтрація PII
    AnalyticsEventRecord,
    TraceRecord,
    sanitize_properties,
    utc_now,
)
from app.config import Settings, get_settings  # Налаштування трасування та Langfuse

logger = logging.getLogger("app.analytics.tracer")


class LangfuseHook:
    """Легкий місток до Langfuse: не потребує пакету `langfuse`, поки не увімкнено."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.enabled = bool(
            settings.langfuse_enabled
            and settings.langfuse_public_key.strip()
            and settings.langfuse_secret_key.strip()
        )
        self._client = client
        if self.enabled and self._client is None:
            try:
                from langfuse import Langfuse  # type: ignore[import-not-found]

                self._client = Langfuse(
                    public_key=settings.langfuse_public_key.strip(),
                    secret_key=settings.langfuse_secret_key.strip(),
                    host=settings.langfuse_host.strip() or "https://cloud.langfuse.com",
                )
            except Exception as exc:  # pragma: no cover - залежить від опціонального пакету
                logger.warning("Langfuse hook disabled (init failed): %s", exc)
                self.enabled = False
                self._client = None

    def send_trace(self, trace: TraceRecord) -> None:
        """Відправляє завершену трасу в Langfuse (якщо увімкнено; помилки не ламають чат)."""
        if not self.enabled or self._client is None:
            return
        try:
            lf_trace = self._client.trace(
                id=trace.trace_id,
                name=trace.operation,
                session_id=trace.session_id,
                user_id=trace.visitor_id,
                metadata={
                    "retrieval_status": trace.retrieval_status,
                    "best_score": trace.best_score,
                    "model": trace.model,
                    "grounded": trace.grounded,
                    "total_latency_ms": trace.total_latency_ms,
                    "error_type": trace.error_type,
                    **sanitize_properties(trace.metadata),
                },
            )
            for span in trace.spans:
                lf_trace.span(
                    name=str(span.get("name") or "step"),
                    metadata=sanitize_properties(span),
                )
        except Exception as exc:  # pragma: no cover - захист від мережевих збоїв Langfuse
            logger.warning("Langfuse send_trace failed: %s", exc)

    def send_event(self, event: AnalyticsEventRecord) -> None:
        """Відправляє аналітичну подію в Langfuse (якщо увімкнено)."""
        if not self.enabled or self._client is None:
            return
        try:
            self._client.event(
                trace_id=event.trace_id,
                name=event.event_type.value,
                metadata={
                    "session_id": event.session_id,
                    "visitor_id": event.visitor_id,
                    **sanitize_properties(event.properties),
                },
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("Langfuse send_event failed: %s", exc)


class TraceBuilder:
    """Допоміжний конструктор для вимірювання тривалості кроків у межах одного запиту."""

    def __init__(
        self,
        operation: str,
        *,
        session_id: str | None = None,
        visitor_id: str | None = None,
        created_at: datetime | None = None,
    ) -> None:
        self.trace_id = uuid4().hex
        self.operation = operation
        self.session_id = session_id
        self.visitor_id = visitor_id
        self.created_at = created_at or utc_now()
        self._started_perf = time.perf_counter()

        self.retrieval_status: str | None = None
        self.best_score: float | None = None
        self.model: str | None = None
        self.grounded: bool | None = None
        self.retrieval_latency_ms: float | None = None
        self.llm_latency_ms: float | None = None
        self.error_type: str | None = None
        self.spans: list[dict[str, Any]] = []
        self.metadata: dict[str, Any] = {}

    def add_span(
        self,
        name: str,
        *,
        duration_ms: float | None = None,
        **attrs: Any,
    ) -> None:
        """Додає крок (span) усередину траси для детального розбору затримок."""
        span: dict[str, Any] = {"name": name}
        if duration_ms is not None:
            span["duration_ms"] = round(duration_ms, 2)
        span.update(sanitize_properties(attrs))
        self.spans.append(span)

    def build(self) -> TraceRecord:
        """Завершує вимірювання часу та збирає фінальний `TraceRecord`."""
        total_ms = (time.perf_counter() - self._started_perf) * 1000.0
        return TraceRecord(
            trace_id=self.trace_id,
            operation=self.operation,
            session_id=self.session_id,
            visitor_id=self.visitor_id,
            retrieval_status=self.retrieval_status,
            best_score=self.best_score,
            model=self.model,
            grounded=self.grounded,
            total_latency_ms=round(total_ms, 2),
            retrieval_latency_ms=self.retrieval_latency_ms,
            llm_latency_ms=self.llm_latency_ms,
            error_type=self.error_type,
            spans=self.spans,
            metadata=sanitize_properties(self.metadata),
            created_at=self.created_at,
        )


def log_structured_trace(trace: TraceRecord) -> None:
    """Пише структурований JSON-рядок про трасу у стандартний логер Python."""
    payload = {
        "type": "trace",
        "trace_id": trace.trace_id,
        "operation": trace.operation,
        "session_id": trace.session_id,
        "retrieval_status": trace.retrieval_status,
        "best_score": trace.best_score,
        "model": trace.model,
        "grounded": trace.grounded,
        "total_latency_ms": trace.total_latency_ms,
        "error_type": trace.error_type,
    }
    logger.info(json.dumps(payload, ensure_ascii=False))


def get_langfuse_hook(settings: Settings | None = None) -> LangfuseHook:
    """Створює `LangfuseHook` із поточних налаштувань."""
    return LangfuseHook(settings or get_settings())
