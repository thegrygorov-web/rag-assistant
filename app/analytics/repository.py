"""Stage 9: SQLite repositories for analytics events and execution traces.

All SQL lives inside `AnalyticsRepository` and `TraceRepository` so that
migrating from SQLite to PostgreSQL or ClickHouse later requires zero changes
in business logic or API routes.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import json  # Серіалізація властивостей подій та спанів траси у JSON-рядки для SQLite
import sqlite3  # Типізація рядків результату SQLite
from datetime import datetime, timezone  # Робота з часом у стандарті UTC
from typing import Any  # Підказки типів для словників агрегації
from uuid import uuid4  # Генерація унікальних event_id та trace_id

from app.analytics.events import (  # Моделі подій, трас і фільтр персональних даних
    AnalyticsEventRecord,
    AnalyticsEventType,
    TraceRecord,
    sanitize_properties,
    utc_now,
)
from app.sessions.repository import SQLiteDatabase  # Спільне підключення до SQLite


def _dt_to_iso(value: datetime | None) -> str:
    """Перетворює `datetime` у рядок ISO-8601 (завжди у UTC)."""
    ts = value or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.isoformat()


def _iso_to_dt(value: str | None) -> datetime:
    """Відновлює `datetime` з рядка ISO-8601."""
    if not value:
        return utc_now()
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class AnalyticsRepository:
    """Репозиторій для збереження та вибірки аналітичних подій (`analytics_events`)."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> AnalyticsEventRecord:
        return AnalyticsEventRecord(
            event_id=row["event_id"],
            event_type=AnalyticsEventType(row["event_type"]),
            session_id=row["session_id"],
            visitor_id=row["visitor_id"],
            trace_id=row["trace_id"],
            properties=json.loads(row["properties_json"] or "{}"),
            created_at=_iso_to_dt(row["created_at"]),
        )

    def record(
        self,
        event_type: AnalyticsEventType,
        *,
        session_id: str | None = None,
        visitor_id: str | None = None,
        trace_id: str | None = None,
        properties: dict[str, Any] | None = None,
        created_at: datetime | None = None,
    ) -> AnalyticsEventRecord:
        """Записує одну аналітичну подію (без персональних даних) у SQLite."""
        cleaned_props = sanitize_properties(properties)
        record = AnalyticsEventRecord(
            event_id=uuid4().hex,
            event_type=event_type,
            session_id=session_id,
            visitor_id=visitor_id,
            trace_id=trace_id,
            properties=cleaned_props,
            created_at=created_at or utc_now(),
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO analytics_events (
                    event_id, event_type, session_id, visitor_id, trace_id,
                    properties_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.event_type.value,
                    record.session_id,
                    record.visitor_id,
                    record.trace_id,
                    json.dumps(record.properties, ensure_ascii=False),
                    _dt_to_iso(record.created_at),
                ),
            )
        return record

    def list_events(
        self,
        *,
        session_id: str | None = None,
        event_type: AnalyticsEventType | None = None,
        limit: int = 100,
    ) -> list[AnalyticsEventRecord]:
        """Повертає останні події (опційно з фільтром по сесії або типу)."""
        clauses: list[str] = []
        params: list[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type.value)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(limit, 500))
        params.append(safe_limit)

        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM analytics_events
                {where_sql}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        # Повертаємо у хронологічному порядку (від старіших до новіших) при вибірці за сесією.
        records = [self._row_to_record(r) for r in rows]
        if session_id:
            records.reverse()
        return records

    def count_by_type(self) -> dict[str, int]:
        """Повертає словник `{event_type: count}` для швидкого огляду воронки та збоїв."""
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT event_type, COUNT(*) AS cnt
                FROM analytics_events
                GROUP BY event_type
                ORDER BY cnt DESC
                """
            ).fetchall()
        return {str(row["event_type"]): int(row["cnt"]) for row in rows}


class TraceRepository:
    """Репозиторій для збереження та інспекції трас виконання (`traces`)."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> TraceRecord:
        return TraceRecord(
            trace_id=row["trace_id"],
            operation=row["operation"],
            session_id=row["session_id"],
            visitor_id=row["visitor_id"],
            retrieval_status=row["retrieval_status"],
            best_score=row["best_score"],
            model=row["model"],
            grounded=(
                bool(row["grounded"]) if row["grounded"] is not None else None
            ),
            total_latency_ms=float(row["total_latency_ms"] or 0.0),
            retrieval_latency_ms=row["retrieval_latency_ms"],
            llm_latency_ms=row["llm_latency_ms"],
            error_type=row["error_type"],
            spans=json.loads(row["spans_json"] or "[]"),
            metadata=json.loads(row["metadata_json"] or "{}"),
            created_at=_iso_to_dt(row["created_at"]),
        )

    def save(self, trace: TraceRecord) -> TraceRecord:
        """Зберігає трасу виконання (без персональних даних) у SQLite."""
        cleaned_meta = sanitize_properties(trace.metadata)
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO traces (
                    trace_id, operation, session_id, visitor_id,
                    retrieval_status, best_score, model, grounded,
                    total_latency_ms, retrieval_latency_ms, llm_latency_ms,
                    error_type, spans_json, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace.trace_id,
                    trace.operation,
                    trace.session_id,
                    trace.visitor_id,
                    trace.retrieval_status,
                    trace.best_score,
                    trace.model,
                    (1 if trace.grounded else 0)
                    if trace.grounded is not None
                    else None,
                    round(trace.total_latency_ms, 2),
                    round(trace.retrieval_latency_ms, 2)
                    if trace.retrieval_latency_ms is not None
                    else None,
                    round(trace.llm_latency_ms, 2)
                    if trace.llm_latency_ms is not None
                    else None,
                    trace.error_type,
                    json.dumps(trace.spans, ensure_ascii=False),
                    json.dumps(cleaned_meta, ensure_ascii=False),
                    _dt_to_iso(trace.created_at),
                ),
            )
        return trace

    def list_traces(
        self,
        *,
        session_id: str | None = None,
        retrieval_status: str | None = None,
        limit: int = 50,
    ) -> list[TraceRecord]:
        """Повертає останні траси для інспекції (з фільтром по сесії чи статусу пошуку)."""
        clauses: list[str] = []
        params: list[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if retrieval_status:
            clauses.append("retrieval_status = ?")
            params.append(retrieval_status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(limit, 200))
        params.append(safe_limit)

        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM traces
                {where_sql}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def summary_stats(self) -> dict[str, Any]:
        """Агрегована статистика по трасах: кількість, середня затримка та розбивка за статусами."""
        with self.db.connect() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_traces,
                    AVG(total_latency_ms) AS avg_total_latency_ms,
                    AVG(retrieval_latency_ms) AS avg_retrieval_latency_ms,
                    AVG(llm_latency_ms) AS avg_llm_latency_ms
                FROM traces
                """
            ).fetchone()
            status_rows = conn.execute(
                """
                SELECT retrieval_status, COUNT(*) AS cnt
                FROM traces
                WHERE retrieval_status IS NOT NULL
                GROUP BY retrieval_status
                ORDER BY cnt DESC
                """
            ).fetchall()

        return {
            "total_traces": int(agg["total_traces"] or 0),
            "avg_total_latency_ms": round(float(agg["avg_total_latency_ms"] or 0.0), 2),
            "avg_retrieval_latency_ms": round(
                float(agg["avg_retrieval_latency_ms"] or 0.0), 2
            ),
            "avg_llm_latency_ms": round(float(agg["avg_llm_latency_ms"] or 0.0), 2),
            "retrieval_status_counts": {
                str(r["retrieval_status"]): int(r["cnt"]) for r in status_rows
            },
        }
