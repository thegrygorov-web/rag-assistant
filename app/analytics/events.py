"""Stage 9: Analytics event definitions, records, and PII sanitization."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from dataclasses import dataclass, field  # Зручні структури даних для подій і трас
from datetime import datetime, timezone  # Точний час у стандарті UTC
from enum import Enum  # Фіксований перелік дозволених типів аналітичних подій
from typing import Any  # Підказка типу для довільних властивостей події


def utc_now() -> datetime:
    """Повертає поточний час у часовому поясі UTC."""
    return datetime.now(timezone.utc)


class AnalyticsEventType(str, Enum):
    """Усі аналітичні події життєвого циклу розмови (PROJECT_CONTEXT.md, розділ 4)."""

    # Події інтерфейсу віджета
    WIDGET_OPENED = "WIDGET_OPENED"
    WIDGET_CLOSED = "WIDGET_CLOSED"

    # Події життєвого циклу сесії
    SESSION_RESUMED = "SESSION_RESUMED"
    SESSION_ENDED = "SESSION_ENDED"

    # Події діалогу та пошуку (RAG)
    MESSAGE_SENT = "MESSAGE_SENT"
    BOT_RESPONSE = "BOT_RESPONSE"
    FOLLOWUP_ASKED = "FOLLOWUP_ASKED"
    FOLLOWUP_ANSWERED = "FOLLOWUP_ANSWERED"
    TOPIC_CHANGED = "TOPIC_CHANGED"
    NO_CONTEXT = "NO_CONTEXT"
    LOW_RELEVANCE = "LOW_RELEVANCE"
    OFF_TOPIC = "OFF_TOPIC"

    # Аналітичні сигнали про потреби клієнта (зберігаються окремо від дослівного тексту)
    PAIN_DETECTED = "PAIN_DETECTED"
    NEED_DETECTED = "NEED_DETECTED"

    # Рекомендації та взаємодія з матеріалами DATAFOREST
    SERVICE_RECOMMENDED = "SERVICE_RECOMMENDED"
    CASE_VIEWED = "CASE_VIEWED"
    ARTICLE_VIEWED = "ARTICLE_VIEWED"

    # Воронка Lead Magnet і доставки (без персональних даних у самій аналітиці)
    LEAD_MAGNET_OFFERED = "LEAD_MAGNET_OFFERED"
    LEAD_MAGNET_REQUESTED = "LEAD_MAGNET_REQUESTED"
    EMAIL_SUBMITTED = "EMAIL_SUBMITTED"
    LEAD_CAPTURED = "LEAD_CAPTURED"
    RESOURCE_DELIVERY_SUCCEEDED = "RESOURCE_DELIVERY_SUCCEEDED"
    RESOURCE_DELIVERY_FAILED = "RESOURCE_DELIVERY_FAILED"

    # Технічні збої (ніколи не маскуються під NO_CONTEXT)
    TECHNICAL_ERROR = "TECHNICAL_ERROR"


# Події, які може надсилати сам фронтенд-віджет через POST /analytics/events.
WIDGET_ALLOWED_EVENTS: frozenset[AnalyticsEventType] = frozenset(
    {
        AnalyticsEventType.WIDGET_OPENED,
        AnalyticsEventType.WIDGET_CLOSED,
        AnalyticsEventType.CASE_VIEWED,
        AnalyticsEventType.ARTICLE_VIEWED,
    }
)

# Ключі, які ніколи не повинні потрапляти в аналітику або траси (захист персональних даних).
_PII_KEYS: frozenset[str] = frozenset(
    {"email", "user_email", "recipient", "to", "phone", "password", "api_key"}
)


def sanitize_properties(properties: dict[str, Any] | None) -> dict[str, Any]:
    """Видаляє потенційні персональні дані (напр., email) перед записом в аналітику."""
    if not properties:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in properties.items():
        if key.lower() in _PII_KEYS:
            continue
        if isinstance(value, dict):
            cleaned[key] = sanitize_properties(value)
        else:
            cleaned[key] = value
    return cleaned


@dataclass
class AnalyticsEventRecord:
    """Один запис аналітичної події в таблиці `analytics_events`."""

    event_id: str
    event_type: AnalyticsEventType
    session_id: str | None = None
    visitor_id: str | None = None
    trace_id: str | None = None
    properties: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=utc_now)


@dataclass
class TraceRecord:
    """Один запис трасування виконання (RAG-хід, доставка ліда тощо) для інспекції якості."""

    trace_id: str
    operation: str  # Напр.: "chat_turn", "lead_delivery"
    session_id: str | None = None
    visitor_id: str | None = None
    retrieval_status: str | None = None
    best_score: float | None = None
    model: str | None = None
    grounded: bool | None = None
    total_latency_ms: float = 0.0
    retrieval_latency_ms: float | None = None
    llm_latency_ms: float | None = None
    error_type: str | None = None
    spans: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=utc_now)
