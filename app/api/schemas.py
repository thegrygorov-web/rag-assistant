"""Stage 5: Pydantic request and response contracts for the HTTP API."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from typing import Any  # Підказка типу для довільних властивостей аналітики/трас (Stage 9)

from pydantic import BaseModel, Field  # Базові класи для валідації JSON на вході й виході API


class ChatRequest(BaseModel):
    """Вхідний JSON-запит до ендпоінта `POST /chat`."""

    message: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Visitor question in plain text.",
    )
    session_id: str | None = Field(
        default=None,
        description="Existing conversation session ID (omit to start a new session).",
    )
    visitor_id: str | None = Field(
        default=None,
        description="Anonymous visitor identifier tracked by the widget.",
    )
    content_type: str | None = Field(
        default=None,
        description="Optional metadata filter (e.g. service_page, case_study, article).",
    )
    service_category: str | None = Field(
        default=None,
        description="Optional category filter (e.g. data_engineering, generative_ai).",
    )


class SourceReference(BaseModel):
    """Посилання на перевірене джерело або рекомендацію DATAFOREST."""

    title: str
    url: str | None = None
    content_type: str
    score: float | None = None


class LeadMagnetOffer(BaseModel):
    """Дані запропонованого Lead Magnet (без запиту email до явної згоди користувача)."""

    title: str
    description: str


class ChatResponse(BaseModel):
    """Вихідний JSON-контракт від `POST /chat`."""

    session_id: str
    visitor_id: str
    state: str
    resumed: bool = False
    topic_changed: bool = False
    answer: str
    status: str = Field(
        ...,
        description="SUFFICIENT, LOW_RELEVANCE, OFF_TOPIC, NO_CONTEXT, or TECHNICAL_ERROR.",
    )
    grounded: bool
    model: str
    sources: list[SourceReference] = Field(default_factory=list)
    recommendations: list[SourceReference] = Field(default_factory=list)
    lead_magnet_offer: LeadMagnetOffer | None = None
    error_type: str | None = None


class SessionMessageItem(BaseModel):
    """Одне повідомлення з історії сесії (дослівний текст окремо від аналітики)."""

    message_id: str
    role: str
    verbatim_text: str
    state_at_time: str
    retrieval_status: str | None = None
    grounded: bool | None = None
    created_at: str


class SessionDetailsResponse(BaseModel):
    """Детальний стан сесії та її історія повідомлень для `GET /sessions/{session_id}`."""

    session_id: str
    visitor_id: str
    state: str
    previous_state: str | None = None
    qualification_turns: int
    detected_intent: str | None = None
    detected_needs: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    lead_magnet_offered: bool = False
    closed_reason: str | None = None
    created_at: str
    last_activity_at: str
    abandoned_at: str | None = None
    messages: list[SessionMessageItem] = Field(default_factory=list)


class SessionCloseRequest(BaseModel):
    """Запит на закриття сесії (наприклад, коли відвідувач закрив віджет)."""

    reason: str = Field(
        default="USER_CLOSED",
        description="Close reason (e.g. USER_CLOSED, TOPIC_COMPLETED, USER_DECLINED).",
    )


class SessionCloseResponse(BaseModel):
    """Відповідь після закриття сесії."""

    session_id: str
    state: str
    closed_reason: str | None = None


class LeadDeliverRequest(BaseModel):
    """Запит на збереження контакту та надсилання Lead Magnet на email (Stage 8)."""

    session_id: str = Field(..., min_length=1)
    email: str = Field(..., min_length=1, max_length=254)
    consent: bool = Field(
        default=True,
        description="Explicit visitor consent to receive the Lead Magnet by email.",
    )


class LeadDeliverResponse(BaseModel):
    """Результат валідації email, збереження ліда та доставки матеріалу."""

    session_id: str
    state: str
    contact_id: str | None = None
    lead_captured: bool
    delivery_status: str = Field(
        ...,
        description="CONSENT_REQUIRED, INVALID_EMAIL, SUCCEEDED, or FAILED.",
    )
    message: str
    error: str | None = None


class AnalyticsEventCreateRequest(BaseModel):
    """Запит від віджета на фіксацію UI-події (Stage 9)."""

    event_type: str = Field(..., min_length=1, max_length=64)
    session_id: str | None = None
    visitor_id: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)


class AnalyticsEventItem(BaseModel):
    """Один запис аналітичної події для `GET /analytics/events`."""

    event_id: str
    event_type: str
    session_id: str | None = None
    visitor_id: str | None = None
    trace_id: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class AnalyticsEventsResponse(BaseModel):
    """Список аналітичних подій."""

    count: int
    events: list[AnalyticsEventItem] = Field(default_factory=list)


class TraceItem(BaseModel):
    """Один запис трасування виконання для `GET /analytics/traces`."""

    trace_id: str
    operation: str
    session_id: str | None = None
    visitor_id: str | None = None
    retrieval_status: str | None = None
    best_score: float | None = None
    model: str | None = None
    grounded: bool | None = None
    total_latency_ms: float
    retrieval_latency_ms: float | None = None
    llm_latency_ms: float | None = None
    error_type: str | None = None
    spans: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class TracesResponse(BaseModel):
    """Список трас виконання."""

    count: int
    traces: list[TraceItem] = Field(default_factory=list)


class TraceSummaryStats(BaseModel):
    """Агрегована статистика затримок і статусів пошуку по трасах."""

    total_traces: int
    avg_total_latency_ms: float
    avg_retrieval_latency_ms: float
    avg_llm_latency_ms: float
    retrieval_status_counts: dict[str, int] = Field(default_factory=dict)


class AnalyticsSummaryResponse(BaseModel):
    """Зведена аналітика подій та трас (`GET /analytics/summary`)."""

    total_events: int
    events_by_type: dict[str, int] = Field(default_factory=dict)
    traces: TraceSummaryStats
