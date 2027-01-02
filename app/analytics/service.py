"""Stage 9: Analytics & Tracing orchestrator service."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import json  # Форматує структуровані JSON-логи подій
import logging  # Стандартний логер Python
from datetime import datetime  # Точний час у UTC
from typing import Any, Callable  # Підказки типів для ін'єкції годинника

from app.analytics.events import (  # Типи подій і записи
    AnalyticsEventRecord,
    AnalyticsEventType,
    TraceRecord,
    sanitize_properties,
    utc_now,
)
from app.analytics.repository import AnalyticsRepository, TraceRepository  # SQLite-репозиторії
from app.analytics.tracer import LangfuseHook, log_structured_trace  # Langfuse-хук та JSON-логи
from app.config import Settings, get_settings  # Налаштування з .env
from app.sessions.repository import SQLiteDatabase  # Спільне підключення до SQLite

logger = logging.getLogger("app.analytics.events")


class AnalyticsService:
    """Центральний сервіс для запису аналітичних подій і трас виконання."""

    def __init__(
        self,
        event_repo: AnalyticsRepository,
        trace_repo: TraceRepository,
        *,
        settings: Settings | None = None,
        langfuse_hook: LangfuseHook | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.events = event_repo
        self.traces = trace_repo
        self.settings = settings or get_settings()
        self.langfuse = langfuse_hook or LangfuseHook(self.settings)
        self._clock = clock

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        langfuse_hook: LangfuseHook | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> AnalyticsService:
        """Створює `AnalyticsService` із налаштувань `.env` та локальної SQLite."""
        cfg = settings or get_settings()
        db = SQLiteDatabase(cfg.sqlite_db_path)
        return cls(
            AnalyticsRepository(db),
            TraceRepository(db),
            settings=cfg,
            langfuse_hook=langfuse_hook,
            clock=clock,
        )

    def track_event(
        self,
        event_type: AnalyticsEventType,
        *,
        session_id: str | None = None,
        visitor_id: str | None = None,
        trace_id: str | None = None,
        properties: dict[str, Any] | None = None,
        created_at: datetime | None = None,
    ) -> AnalyticsEventRecord:
        """Записує подію в SQLite, у структурований лог та (за потреби) у Langfuse."""
        record = self.events.record(
            event_type,
            session_id=session_id,
            visitor_id=visitor_id,
            trace_id=trace_id,
            properties=properties,
            created_at=created_at or self._clock(),
        )
        logger.info(
            json.dumps(
                {
                    "type": "event",
                    "event_id": record.event_id,
                    "event_type": record.event_type.value,
                    "session_id": record.session_id,
                    "trace_id": record.trace_id,
                    "properties": sanitize_properties(record.properties),
                },
                ensure_ascii=False,
            )
        )
        self.langfuse.send_event(record)
        return record

    def record_trace(self, trace: TraceRecord) -> TraceRecord:
        """Зберігає трасу виконання в SQLite, структурований лог та Langfuse (якщо увімкнено)."""
        if not self.settings.tracing_enabled:
            return trace
        saved = self.traces.save(trace)
        log_structured_trace(saved)
        self.langfuse.send_trace(saved)
        return saved

    def get_summary(self) -> dict[str, Any]:
        """Повертає зведену аналітику (кількість подій за типами + статистику трас)."""
        event_counts = self.events.count_by_type()
        trace_stats = self.traces.summary_stats()
        return {
            "total_events": sum(event_counts.values()),
            "events_by_type": event_counts,
            "traces": trace_stats,
        }
