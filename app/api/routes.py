"""HTTP endpoints for the Dataforest RAG Assistant."""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from functools import lru_cache  # Кешує важкі об'єкти (модель ембеддінгів, клієнт Qdrant), щоб не завантажувати їх на кожен запит
from typing import Any  # Підказка типу для об'єктів, які можна підмінити в тестах

from fastapi import APIRouter, Depends  # Інструменти FastAPI для створення маршрутів та ін'єкції залежностей

# Наші власні модулі проєкту:
from app.api.schemas import (  # Pydantic-схеми вхідного та вихідного JSON для /chat
    ChatRequest,
    ChatResponse,
    LeadMagnetOffer,
    SourceReference,
)
from app.config import Settings, get_settings  # Налаштування з .env
from app.rag.catalog import FallbackCatalog  # Перевірений каталог послуг/кейсів/статей та Lead Magnet
from app.rag.embeddings import get_embeddings  # Локальна модель ембеддінгів BAAI/bge-small-en-v1.5
from app.rag.generator import generate_rag_reply  # Головна функція RAG (пошук + Gemini або fallback)
from app.rag.vectorstore import get_qdrant_client, get_vector_store  # Підключення до Qdrant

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
    settings: Settings = Depends(get_settings),
    vector_store: Any = Depends(get_vector_store_dep),
    catalog: FallbackCatalog = Depends(get_catalog_dep),
    llm: Any = Depends(get_llm_dep),
) -> ChatResponse:
    """Accept a visitor question, run grounded RAG retrieval, and return a safe response."""
    outcome = generate_rag_reply(
        payload.message,
        vector_store=vector_store,
        llm=llm,
        catalog=catalog,
        content_type=payload.content_type,
        service_category=payload.service_category,
        settings=settings,
    )

    lead_magnet_offer = None
    if outcome.lead_magnet_offered and outcome.lead_magnet_title:
        lead_magnet_offer = LeadMagnetOffer(
            title=outcome.lead_magnet_title,
            description=outcome.lead_magnet_description or "",
        )

    return ChatResponse(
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
