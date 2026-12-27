"""Stage 8: Separate SQLite storage for captured leads/contacts.

Per project rules, visitor contact details (email + consent + delivery status)
are stored in a dedicated `contacts` table separate from session analytics.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import sqlite3  # Стандартна легка база даних Python
from dataclasses import dataclass, field  # Зручні контейнери для записів контактів
from datetime import datetime  # Робота з часовими мітками
from enum import Enum  # Фіксований перелік статусів доставки листа
from uuid import uuid4  # Генерація унікальних ID контактів

# Повторно використовуємо спільний клас підключення до SQLite та хелпери часу:
from app.sessions.repository import SQLiteDatabase, _dt_to_iso, _iso_to_dt, utc_now


class DeliveryStatus(str, Enum):
    """Статуси доставки Lead Magnet (окремо від факту збереження контакту)."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


@dataclass
class ContactRecord:
    """Один збережений контакт відвідувача (LEAD_CAPTURED) та статус його доставки."""

    contact_id: str
    session_id: str
    visitor_id: str
    email: str
    consent_given: bool
    consent_source: str
    lead_magnet_title: str
    delivery_status: DeliveryStatus = DeliveryStatus.PENDING
    provider: str = "mock"
    delivery_error: str | None = None
    created_at: datetime = field(default_factory=utc_now)
    delivered_at: datetime | None = None


class ContactRepository:
    """Репозиторій для таблиці `contacts` (окремо від аналітики та повідомлень)."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self.db = db
        self._init_schema()

    def _init_schema(self) -> None:
        """Створює таблицю `contacts`, якщо її ще немає в базі даних."""
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    contact_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    visitor_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    consent_given INTEGER NOT NULL DEFAULT 1,
                    consent_source TEXT NOT NULL,
                    lead_magnet_title TEXT NOT NULL,
                    delivery_status TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    delivery_error TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_contacts_session_id
                    ON contacts(session_id);

                CREATE INDEX IF NOT EXISTS idx_contacts_email
                    ON contacts(email);
                """
            )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ContactRecord:
        return ContactRecord(
            contact_id=row["contact_id"],
            session_id=row["session_id"],
            visitor_id=row["visitor_id"],
            email=row["email"],
            consent_given=bool(row["consent_given"]),
            consent_source=row["consent_source"],
            lead_magnet_title=row["lead_magnet_title"],
            delivery_status=DeliveryStatus(row["delivery_status"]),
            provider=row["provider"],
            delivery_error=row["delivery_error"],
            created_at=_iso_to_dt(row["created_at"]) or utc_now(),
            delivered_at=_iso_to_dt(row["delivered_at"]),
        )

    def create(
        self,
        *,
        session_id: str,
        visitor_id: str,
        email: str,
        consent_given: bool,
        consent_source: str,
        lead_magnet_title: str,
        provider: str,
        now: datetime | None = None,
    ) -> ContactRecord:
        """Зберігає контакт у статусі `PENDING` (фіксує факт `LEAD_CAPTURED`)."""
        ts = now or utc_now()
        record = ContactRecord(
            contact_id=f"cnt_{uuid4().hex[:16]}",
            session_id=session_id,
            visitor_id=visitor_id,
            email=email,
            consent_given=consent_given,
            consent_source=consent_source,
            lead_magnet_title=lead_magnet_title,
            delivery_status=DeliveryStatus.PENDING,
            provider=provider,
            created_at=ts,
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO contacts (
                    contact_id, session_id, visitor_id, email,
                    consent_given, consent_source, lead_magnet_title,
                    delivery_status, provider, delivery_error,
                    created_at, delivered_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.contact_id,
                    record.session_id,
                    record.visitor_id,
                    record.email,
                    int(record.consent_given),
                    record.consent_source,
                    record.lead_magnet_title,
                    record.delivery_status.value,
                    record.provider,
                    record.delivery_error,
                    _dt_to_iso(record.created_at),
                    _dt_to_iso(record.delivered_at),
                ),
            )
        return record

    def get(self, contact_id: str) -> ContactRecord | None:
        """Повертає контакт за його `contact_id` або `None`."""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM contacts WHERE contact_id = ?",
                (contact_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def find_delivered_for_session(
        self, session_id: str, email: str
    ) -> ContactRecord | None:
        """Перевіряє, чи вже успішно надсилався матеріал на цей email у цій сесії."""
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM contacts
                WHERE session_id = ? AND email = ? AND delivery_status = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (session_id, email, DeliveryStatus.SUCCEEDED.value),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def has_delivered_for_session_or_visitor(
        self, session_id: str, visitor_id: str
    ) -> bool:
        """Перевіряє, чи вже успішно надсилався Lead Magnet у цій сесії або цьому відвідувачу."""
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM contacts
                WHERE (session_id = ? OR visitor_id = ?) AND delivery_status = ?
                LIMIT 1
                """,
                (session_id, visitor_id, DeliveryStatus.SUCCEEDED.value),
            ).fetchone()
        return row is not None

    def mark_delivery_succeeded(
        self, contact_id: str, *, now: datetime | None = None
    ) -> ContactRecord | None:
        """Оновлює статус контакту після реального відправлення листа (`RESOURCE_DELIVERY_SUCCEEDED`)."""
        ts = now or utc_now()
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE contacts
                SET delivery_status = ?,
                    delivery_error = NULL,
                    delivered_at = ?
                WHERE contact_id = ?
                """,
                (DeliveryStatus.SUCCEEDED.value, _dt_to_iso(ts), contact_id),
            )
        return self.get(contact_id)

    def mark_delivery_failed(
        self, contact_id: str, error: str
    ) -> ContactRecord | None:
        """Фіксує помилку доставки (`RESOURCE_DELIVERY_FAILED`), зберігаючи контакт у базі."""
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE contacts
                SET delivery_status = ?,
                    delivery_error = ?
                WHERE contact_id = ?
                """,
                (DeliveryStatus.FAILED.value, error[:500], contact_id),
            )
        return self.get(contact_id)

    def list_by_session(self, session_id: str) -> list[ContactRecord]:
        """Повертає всі контакти, збережені в межах вказаної сесії."""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM contacts WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]
