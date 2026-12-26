"""Stage 5: Pydantic request and response contracts for the HTTP API."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from pydantic import BaseModel, Field  # Базові класи для валідації JSON на вході й виході API


class ChatRequest(BaseModel):
    """Вхідний JSON-запит до ендпоінта `POST /chat`."""

    message: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Visitor question in plain text.",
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

    answer: str
    status: str = Field(
        ...,
        description="SUFFICIENT, LOW_RELEVANCE, NO_CONTEXT, or TECHNICAL_ERROR.",
    )
    grounded: bool
    model: str
    sources: list[SourceReference] = Field(default_factory=list)
    recommendations: list[SourceReference] = Field(default_factory=list)
    lead_magnet_offer: LeadMagnetOffer | None = None
    error_type: str | None = None
