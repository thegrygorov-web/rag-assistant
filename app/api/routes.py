"""HTTP endpoints for the Dataforest RAG Assistant."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from functools import lru_cache  # Кешує важкі об'єкти (модель ембеддінгів, клієнт Qdrant), щоб не завантажувати їх на кожен запит
from typing import Any  # Підказка типу для об'єктів, які можна підмінити в тестах

from fastapi import APIRouter, Depends, HTTPException  # Інструменти FastAPI для створення маршрутів, ін'єкції залежностей та HTTP-помилок

# Наші власні модулі проєкту:
from app.api.schemas import (  # Pydantic-схеми вхідного та вихідного JSON для API
    ChatRequest,
    ChatResponse,
    LeadDeliverRequest,
    LeadDeliverResponse,
    LeadMagnetOffer,
    SessionCloseRequest,
    SessionCloseResponse,
    SessionDetailsResponse,
    SessionMessageItem,
    SourceReference,
)
from app.config import Settings, get_settings  # Налаштування з .env
from app.leads.service import LeadService, SessionNotFoundError  # Сервіс Lead Magnet і доставки email (Stage 8)
from app.rag.catalog import FallbackCatalog  # Перевірений каталог послуг/кейсів/статей та Lead Magnet
from app.rag.embeddings import get_embeddings  # Локальна модель ембеддінгів BAAI/bge-small-en-v1.5
from app.rag.vectorstore import get_qdrant_client, get_vector_store  # Підключення до Qdrant
from app.sessions.service import SessionService  # Оркестратор сесій та 14-станової машини (Stage 6)

router = APIRouter()


@lru_cache
def _get_cached_catalog() -> FallbackCatalog:
    """Один раз завантажує fallback-каталог із `chunks.jsonl` і тримає в пам'яті."""
    return FallbackCatalog.from_chunks_file()


@lru_cache
def _get_cached_vector_store():
    """Один раз ініціалізує ембеддінги та підключення до локального Qdrant."""
    settings = get_settings()
    embeddings = get_embeddings(settings)
    client = get_qdrant_client(settings)
    return get_vector_store(client, settings.qdrant_collection, embeddings)


def get_catalog_dep() -> FallbackCatalog:
    """Dependency для отримання каталогу (легко підмінюється в тестах)."""
    return _get_cached_catalog()


def get_vector_store_dep() -> Any:
    """Dependency для отримання векторного сховища (легко підмінюється в тестах)."""
    return _get_cached_vector_store()


def get_llm_dep() -> Any:
    """Dependency для LLM; за замовчуванням повертає None, щоб Gemini створювався лише при SUFFICIENT-контексті."""
    return None


@lru_cache
def _get_cached_session_service() -> SessionService:
    """Один раз ініціалізує сервіс сесій із локальною базою SQLite."""
    return SessionService.from_settings(get_settings())


def get_session_service_dep() -> SessionService:
    """Dependency для сервісу сесій (легко підмінюється в тестах)."""
    return _get_cached_session_service()


@lru_cache
def _get_cached_lead_service() -> LeadService:
    """Один раз ініціалізує сервіс Lead Magnet (контакти в SQLite + email-відправник)."""
    return LeadService.from_settings(get_settings())


def get_lead_service_dep() -> LeadService:
    """Dependency для сервісу доставки Lead Magnet (легко підмінюється в тестах)."""
    return _get_cached_lead_service()


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    """Verify that the backend service is running and configuration loads cleanly."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "env": settings.app_env,
    }


@router.post("/chat", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    vector_store: Any = Depends(get_vector_store_dep),
    catalog: FallbackCatalog = Depends(get_catalog_dep),
    llm: Any = Depends(get_llm_dep),
    session_service: SessionService = Depends(get_session_service_dep),
) -> ChatResponse:
    """Accept a visitor question, manage session state, run grounded RAG, and return a safe response."""
    turn = session_service.handle_chat_turn(
        payload.message,
        session_id=payload.session_id,
        visitor_id=payload.visitor_id,
        vector_store=vector_store,
        llm=llm,
        catalog=catalog,
        content_type=payload.content_type,
        service_category=payload.service_category,
    )
    outcome = turn.outcome

    lead_magnet_offer = None
    if outcome.lead_magnet_offered and outcome.lead_magnet_title:
        lead_magnet_offer = LeadMagnetOffer(
            title=outcome.lead_magnet_title,
            description=outcome.lead_magnet_description or "",
        )

    return ChatResponse(
        session_id=turn.session.session_id,
        visitor_id=turn.session.visitor_id,
        state=turn.session.state.value,
        resumed=turn.resumed,
        topic_changed=turn.topic_changed,
        answer=outcome.answer,
        status=outcome.status.value,
        grounded=outcome.grounded,
        model=outcome.model,
        sources=[
            SourceReference(
                title=src.title,
                url=src.url,
                content_type=src.content_type,
                score=src.score,
            )
            for src in outcome.sources
        ],
        recommendations=[
            SourceReference(
                title=rec.title,
                url=rec.url,
                content_type=rec.content_type,
                score=rec.score,
            )
            for rec in outcome.recommendations
        ],
        lead_magnet_offer=lead_magnet_offer,
        error_type=outcome.error_type,
    )


@router.get("/sessions/{session_id}", response_model=SessionDetailsResponse)
def get_session(
    session_id: str,
    session_service: SessionService = Depends(get_session_service_dep),
) -> SessionDetailsResponse:
    """Return current session state (applying inactivity timeout if due) and message history."""
    result = session_service.get_session_with_messages(session_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")

    session, history = result
    return SessionDetailsResponse(
        session_id=session.session_id,
        visitor_id=session.visitor_id,
        state=session.state.value,
        previous_state=(
            session.previous_state.value if session.previous_state else None
        ),
        qualification_turns=session.qualification_turns,
        detected_intent=session.detected_intent,
        detected_needs=session.detected_needs,
        pain_points=session.pain_points,
        lead_magnet_offered=session.lead_magnet_offered,
        closed_reason=session.closed_reason,
        created_at=session.created_at.isoformat(),
        last_activity_at=session.last_activity_at.isoformat(),
        abandoned_at=(
            session.abandoned_at.isoformat() if session.abandoned_at else None
        ),
        messages=[
            SessionMessageItem(
                message_id=msg.message_id,
                role=msg.role,
                verbatim_text=msg.verbatim_text,
                state_at_time=msg.state_at_time.value,
                retrieval_status=msg.retrieval_status,
                grounded=msg.grounded,
                created_at=msg.created_at.isoformat(),
            )
            for msg in history
        ],
    )


@router.post("/sessions/{session_id}/close", response_model=SessionCloseResponse)
def close_session(
    session_id: str,
    payload: SessionCloseRequest | None = None,
    session_service: SessionService = Depends(get_session_service_dep),
) -> SessionCloseResponse:
    """Record explicit widget/session closure (`USER_CLOSED` is tracked separately from `USER_DECLINED`)."""
    reason = payload.reason if payload is not None else "USER_CLOSED"
    session = session_service.close_session(session_id, reason=reason)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return SessionCloseResponse(
        session_id=session.session_id,
        state=session.state.value,
        closed_reason=session.closed_reason,
    )


@router.post("/leads/deliver", response_model=LeadDeliverResponse)
def deliver_lead_magnet(
    payload: LeadDeliverRequest,
    lead_service: LeadService = Depends(get_lead_service_dep),
) -> LeadDeliverResponse:
    """Validate consent & email, capture contact separately, and deliver the Lead Magnet."""
    try:
        result = lead_service.deliver_lead_magnet(
            session_id=payload.session_id,
            email=payload.email,
            consent=payload.consent,
            consent_source="widget_form",
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return LeadDeliverResponse(
        session_id=result.session_id,
        state=result.state.value,
        contact_id=result.contact_id,
        lead_captured=result.lead_captured,
        delivery_status=result.delivery_status,
        message=result.message,
        error=result.error,
    )
