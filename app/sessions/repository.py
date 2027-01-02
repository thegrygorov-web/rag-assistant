"""Stage 6: SQLite persistence layer behind repository classes.

Keeping SQL queries inside dedicated repository classes (`SessionRepository` and
`MessageRepository`) makes it straightforward to swap SQLite for PostgreSQL in a
later stage without changing the business logic or FastAPI routes.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import json  # Перетворює списки/словники (напр. виявлені потреби) у JSON-рядки для збереження в SQLite
import sqlite3  # Вбудована легка база даних Python (не потребує Docker чи окремого сервера)
from dataclasses import dataclass, field  # Зручні структури даних для записів сесій і повідомлень
from datetime import datetime, timezone  # Робота з часом у стандарті UTC для точних тайм-аутів
from pathlib import Path  # Безпечна робота зі шляхами до файлів на Windows і Linux
from typing import Any  # Підказка типу для довільних метаданих
from uuid import uuid4  # Генератор унікальних ідентифікаторів (session_id, message_id)

# Наш власний модуль станів сесії:
from app.sessions.state_machine import SessionState  # Перелік 14 дозволених станів


def utc_now() -> datetime:
    """Повертає поточний час у часовому поясі UTC."""
    return datetime.now(timezone.utc)


def _dt_to_iso(value: datetime | None) -> str | None:
    """Перетворює об'єкт `datetime` у стандартний текстовий формат ISO-8601 для SQLite."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _iso_to_dt(value: str | None) -> datetime | None:
    """Відновлює об'єкт `datetime` з текстового формату ISO-8601."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class SessionRecord:
    """Стан та аналітичний контекст однієї розмови (сесії) з відвідувачем."""

    session_id: str
    visitor_id: str
    state: SessionState
    previous_state: SessionState | None = None
    qualification_turns: int = 0
    detected_intent: str | None = None
    detected_needs: list[str] = field(default_factory=list)
    pain_points: list[str] = field(default_factory=list)
    last_topic: str | None = None
    lead_magnet_offered: bool = False
    closed_reason: str | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    last_activity_at: datetime = field(default_factory=utc_now)
    abandoned_at: datetime | None = None


@dataclass
class MessageRecord:
    """Одне повідомлення в діалозі: дослівний текст зберігається окремо від аналітики."""

    message_id: str
    session_id: str
    role: str  # "user" або "assistant"
    verbatim_text: str
    state_at_time: SessionState
    retrieval_status: str | None = None
    grounded: bool | None = None
    analytical_metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=utc_now)


class SQLiteDatabase:
    """Керує підключенням до SQLite та створенням таблиць при старті."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Відкриває з'єднання з SQLite з увімкненою підтримкою зовнішніх ключів."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        """Створює таблиці `sessions` і `messages`, якщо їх ще немає."""
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    visitor_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    previous_state TEXT,
                    qualification_turns INTEGER NOT NULL DEFAULT 0,
                    detected_intent TEXT,
                    detected_needs TEXT NOT NULL DEFAULT '[]',
                    pain_points TEXT NOT NULL DEFAULT '[]',
                    last_topic TEXT,
                    lead_magnet_offered INTEGER NOT NULL DEFAULT 0,
                    closed_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_activity_at TEXT NOT NULL,
                    abandoned_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_sessions_visitor_id
                    ON sessions(visitor_id);

                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    verbatim_text TEXT NOT NULL,
                    state_at_time TEXT NOT NULL,
                    retrieval_status TEXT,
                    grounded INTEGER,
                    analytical_metadata TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_session_created
                    ON messages(session_id, created_at);

                CREATE TABLE IF NOT EXISTS analytics_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    session_id TEXT,
                    visitor_id TEXT,
                    trace_id TEXT,
                    properties_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_analytics_events_session
                    ON analytics_events(session_id, created_at);

                CREATE INDEX IF NOT EXISTS idx_analytics_events_type
                    ON analytics_events(event_type, created_at);

                CREATE TABLE IF NOT EXISTS traces (
                    trace_id TEXT PRIMARY KEY,
                    operation TEXT NOT NULL,
                    session_id TEXT,
                    visitor_id TEXT,
                    retrieval_status TEXT,
                    best_score REAL,
                    model TEXT,
                    grounded INTEGER,
                    total_latency_ms REAL NOT NULL DEFAULT 0.0,
                    retrieval_latency_ms REAL,
                    llm_latency_ms REAL,
                    error_type TEXT,
                    spans_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_traces_session
                    ON traces(session_id, created_at);
                """
            )


class SessionRepository:
    """Репозиторій для читання та збереження сесій у SQLite."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> SessionRecord:
        return SessionRecord(
            session_id=row["session_id"],
            visitor_id=row["visitor_id"],
            state=SessionState(row["state"]),
            previous_state=(
                SessionState(row["previous_state"]) if row["previous_state"] else None
            ),
            qualification_turns=int(row["qualification_turns"]),
            detected_intent=row["detected_intent"],
            detected_needs=json.loads(row["detected_needs"] or "[]"),
            pain_points=json.loads(row["pain_points"] or "[]"),
            last_topic=row["last_topic"],
            lead_magnet_offered=bool(row["lead_magnet_offered"]),
            closed_reason=row["closed_reason"],
            created_at=_iso_to_dt(row["created_at"]) or utc_now(),
            updated_at=_iso_to_dt(row["updated_at"]) or utc_now(),
            last_activity_at=_iso_to_dt(row["last_activity_at"]) or utc_now(),
            abandoned_at=_iso_to_dt(row["abandoned_at"]),
        )

    def create(
        self,
        *,
        visitor_id: str | None = None,
        session_id: str | None = None,
        now: datetime | None = None,
    ) -> SessionRecord:
        """Створює нову сесію у початковому стані `INITIALIZED`."""
        ts = now or utc_now()
        record = SessionRecord(
            session_id=session_id or uuid4().hex,
            visitor_id=visitor_id or f"visitor_{uuid4().hex[:12]}",
            state=SessionState.INITIALIZED,
            created_at=ts,
            updated_at=ts,
            last_activity_at=ts,
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, visitor_id, state, previous_state,
                    qualification_turns, detected_intent, detected_needs, pain_points,
                    last_topic, lead_magnet_offered, closed_reason,
                    created_at, updated_at, last_activity_at, abandoned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.session_id,
                    record.visitor_id,
                    record.state.value,
                    None,
                    record.qualification_turns,
                    record.detected_intent,
                    json.dumps(record.detected_needs),
                    json.dumps(record.pain_points),
                    record.last_topic,
                    int(record.lead_magnet_offered),
                    record.closed_reason,
                    _dt_to_iso(record.created_at),
                    _dt_to_iso(record.updated_at),
                    _dt_to_iso(record.last_activity_at),
                    _dt_to_iso(record.abandoned_at),
                ),
            )
        return record

    def get(self, session_id: str) -> SessionRecord | None:
        """Знаходить сесію за її `session_id` або повертає `None`."""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def save(self, record: SessionRecord) -> SessionRecord:
        """Оновлює існуючий запис сесії в базі даних."""
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET visitor_id = ?,
                    state = ?,
                    previous_state = ?,
                    qualification_turns = ?,
                    detected_intent = ?,
                    detected_needs = ?,
                    pain_points = ?,
                    last_topic = ?,
                    lead_magnet_offered = ?,
                    closed_reason = ?,
                    updated_at = ?,
                    last_activity_at = ?,
                    abandoned_at = ?
                WHERE session_id = ?
                """,
                (
                    record.visitor_id,
                    record.state.value,
                    record.previous_state.value if record.previous_state else None,
                    record.qualification_turns,
                    record.detected_intent,
                    json.dumps(record.detected_needs),
                    json.dumps(record.pain_points),
                    record.last_topic,
                    int(record.lead_magnet_offered),
                    record.closed_reason,
                    _dt_to_iso(record.updated_at),
                    _dt_to_iso(record.last_activity_at),
                    _dt_to_iso(record.abandoned_at),
                    record.session_id,
                ),
            )
        return record


class MessageRepository:
    """Репозиторій для збереження дослівних повідомлень і їхніх аналітичних метаданих."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self.db = db

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MessageRecord:
        grounded_raw = row["grounded"]
        return MessageRecord(
            message_id=row["message_id"],
            session_id=row["session_id"],
            role=row["role"],
            verbatim_text=row["verbatim_text"],
            state_at_time=SessionState(row["state_at_time"]),
            retrieval_status=row["retrieval_status"],
            grounded=(bool(grounded_raw) if grounded_raw is not None else None),
            analytical_metadata=json.loads(row["analytical_metadata"] or "{}"),
            created_at=_iso_to_dt(row["created_at"]) or utc_now(),
        )

    def add(
        self,
        *,
        session_id: str,
        role: str,
        verbatim_text: str,
        state_at_time: SessionState,
        retrieval_status: str | None = None,
        grounded: bool | None = None,
        analytical_metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> MessageRecord:
        """Додає повідомлення в історію сесії, не змішуючи дослівний текст з аналітикою."""
        ts = now or utc_now()
        record = MessageRecord(
            message_id=uuid4().hex,
            session_id=session_id,
            role=role,
            verbatim_text=verbatim_text,
            state_at_time=state_at_time,
            retrieval_status=retrieval_status,
            grounded=grounded,
            analytical_metadata=analytical_metadata or {},
            created_at=ts,
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    message_id, session_id, role, verbatim_text,
                    state_at_time, retrieval_status, grounded,
                    analytical_metadata, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.message_id,
                    record.session_id,
                    record.role,
                    record.verbatim_text,
                    record.state_at_time.value,
                    record.retrieval_status,
                    (int(record.grounded) if record.grounded is not None else None),
                    json.dumps(record.analytical_metadata),
                    _dt_to_iso(record.created_at),
                ),
            )
        return record

    def list_by_session(self, session_id: str) -> list[MessageRecord]:
        """Повертає всі повідомлення сесії в хронологічному порядку."""
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE session_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (session_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]
