"""Stage 5: Grounded RAG generation with Gemini API and safe fallback handling.

Combines Stage 4 retrieval (`retrieve_context`) with Google Gemini generation
(`ChatGoogleGenerativeAI`). Unreliable (`LOW_RELEVANCE`) or empty
(`NO_CONTEXT`) retrieval outcomes are never passed to the LLM; instead they use
the verified `FallbackCatalog` and offer the approved Lead Magnet.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import logging  # Стандартний модуль для запису технічних журналів (логів) та помилок
from dataclasses import dataclass, field  # Зручні контейнери для структурованих результатів
from typing import Any  # Підказка типу для об'єктів, які можуть мати різні реалізації (напр. моки в тестах)

from langchain_core.messages import HumanMessage, SystemMessage  # Стандартні повідомлення LangChain (роль системи та користувача)
from langchain_google_genai import ChatGoogleGenerativeAI  # Офіційна інтеграція LangChain з моделями Google Gemini
from langchain_qdrant import QdrantVectorStore  # Клієнт векторної бази Qdrant для пошуку за змістом

# Наші власні модулі з цього проєкту:
from app.config import Settings, get_settings  # Налаштування програми з .env
from app.rag.catalog import (  # Каталог перевірених сторінок DATAFOREST та Lead Magnet
    CONTENT_TYPE_PRIORITY,
    SUPPORTING_CONTENT_TYPES,
    CatalogEntry,
    FallbackCatalog,
)
from app.rag.prompts import SYSTEM_PROMPT, build_user_prompt  # Системні правила (guardrails) та збірка промпта
from app.rag.retriever import RetrievalOutcome, RetrievalStatus, retrieve_context  # Пошук зі статусами (Stage 4)
from app.rag.vectorstore import SearchResult  # Структура одного знайденого фрагмента

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceCitation:
    """Коротке посилання на перевірене джерело DATAFOREST у відповіді."""

    title: str
    url: str | None
    content_type: str
    score: float | None = None
    source_id: str | None = None


@dataclass
class GenerationOutcome:
    """Повний результат роботи RAG-пайплайна (відповідь + статус + джерела/рекомендації)."""

    answer: str
    status: RetrievalStatus
    grounded: bool
    model: str
    sources: list[SourceCitation] = field(default_factory=list)
    recommendations: list[SourceCitation] = field(default_factory=list)
    lead_magnet_offered: bool = False
    lead_magnet_title: str | None = None
    lead_magnet_description: str | None = None
    error_type: str | None = None
    error_message: str | None = None


def get_gemini_llm(settings: Settings | None = None) -> ChatGoogleGenerativeAI:
    """Створює клієнт Gemini API з перевіркою наявності ключа в налаштуваннях."""
    cfg = settings or get_settings()
    api_key = cfg.gemini_api_key.strip()
    if not api_key or api_key.startswith("your_"):
        raise ValueError(
            "GEMINI_API_KEY is not configured. Set a real key in your local .env file."
        )

    # Низька temperature (0.2) робить відповіді стриманішими, точнішими й менш схильними до вигадок.
    # Обмежуємо timeout=25с і max_retries=1, щоб запит не зависав назавжди при збої мережі/API.
    return ChatGoogleGenerativeAI(
        model=cfg.gemini_model,
        google_api_key=api_key,
        temperature=0.2,
        max_output_tokens=600,
        timeout=25,
        max_retries=1,
    )


def _extract_response_text(content: Any) -> str:
    """Дістає чистий текст із відповіді LangChain (підтримує і рядок, і список блоків)."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(p for p in parts if p).strip()
    return str(content or "").strip()


def _deduplicate_sources(hits: list[SearchResult]) -> list[SourceCitation]:
    """Збирає унікальний список джерел із знайдених фрагментів (залишає найвищий score)."""
    by_source: dict[str, SourceCitation] = {}
    for hit in hits:
        existing = by_source.get(hit.source_id)
        if existing is None or (existing.score or 0.0) < hit.score:
            by_source[hit.source_id] = SourceCitation(
                title=hit.document_title,
                url=hit.url,
                content_type=hit.content_type,
                score=round(hit.score, 4),
                source_id=hit.source_id,
            )

    citations = list(by_source.values())
    citations.sort(
        key=lambda c: (-(c.score or 0.0), CONTENT_TYPE_PRIORITY.get(c.content_type, 99))
    )
    return citations


def _catalog_to_citations(entries: list[CatalogEntry]) -> list[SourceCitation]:
    """Перетворює записи fallback-каталогу на формат рекомендацій для API-відповіді."""
    return [
        SourceCitation(
            title=entry.title,
            url=entry.url,
            content_type=entry.content_type,
            score=None,
            source_id=entry.source_id,
        )
        for entry in entries
    ]


def _build_fallback_reply(
    query: str,
    catalog: FallbackCatalog,
    *,
    offer_lead_magnet: bool = True,
) -> tuple[str, list[SourceCitation], bool]:
    """Формує чесну англомовну відповідь без LLM, коли надійного контексту немає.

    Дотримується правил проєкту:
    1. Не вигадує фактів.
    2. Пропонує релевантні перевірені послуги / рішення / кейси / статті з каталогу.
    3. Пропонує Lead Magnet (DATAFOREST Need-to-Solution Phrasebook) лише для релевантних тем,
       але НЕ для повного off-topic (де достатньо посилання на консультацію).
    """
    primary_entries, supporting_entries = catalog.recommend_layered(
        query, max_primary=3, max_supporting=3
    )
    recommendations = _catalog_to_citations(supporting_entries)
    lead_magnet = catalog.lead_magnet

    lines: list[str] = []
    has_relevant_matches = bool(primary_entries or supporting_entries)
    if primary_entries:
        lines.append("Relevant DATAFOREST solutions:")
        for item in primary_entries:
            if item.url:
                lines.append(f"- [**{item.title}**]({item.url})")
            else:
                lines.append(f"- **{item.title}**")
    else:
        lines.append(
            "We will certainly discuss this when you "
            "[book a consultation](https://calendly.com/dataforestai/letstalk)."
        )

    should_offer_magnet = offer_lead_magnet and has_relevant_matches
    if should_offer_magnet:
        lines.append("")
        lines.append(
            f"If you'd like a quick overview of how common business and data challenges map to "
            f"our capabilities, I can also share our **{lead_magnet.title}**—{lead_magnet.description[0].lower()}{lead_magnet.description[1:]} "
            "Let me know if you'd like me to send it to your email."
        )
    return "\n".join(lines), recommendations, should_offer_magnet


def generate_rag_reply(
    query: str,
    *,
    vector_store: QdrantVectorStore | Any,
    llm: Any = None,
    catalog: FallbackCatalog | None = None,
    content_type: str | None = None,
    service_category: str | None = None,
    settings: Settings | None = None,
    offer_lead_magnet: bool = True,
) -> GenerationOutcome:
    """Виконує повний RAG-цикл: пошук контексту -> перевірка порогу -> Gemini або безпечний fallback."""
    cfg = settings or get_settings()
    resolved_catalog = catalog or FallbackCatalog.from_chunks_file()

    # Крок 1: Шукаємо релевантні фрагменти через шар Stage 4, який чітко розрізняє статуси.
    retrieval: RetrievalOutcome = retrieve_context(
        query,
        vector_store=vector_store,
        content_type=content_type,
        service_category=service_category,
        settings=cfg,
    )

    # Крок 2: Якщо впала векторна база або ембеддінги — чесно повертаємо TECHNICAL_ERROR.
    if retrieval.status == RetrievalStatus.TECHNICAL_ERROR:
        return GenerationOutcome(
            answer=(
                "I'm temporarily unable to access our knowledge base due to a technical issue. "
                "Please try again in a moment."
            ),
            status=RetrievalStatus.TECHNICAL_ERROR,
            grounded=False,
            model=cfg.gemini_model,
            error_type=retrieval.error_type,
            error_message=retrieval.error_message,
        )

    # Крок 3: Якщо надійних фрагментів немає (NO_CONTEXT або LOW_RELEVANCE),
    # НЕ передаємо ненадійні шматки в Gemini — працюємо через перевірений fallback-каталог.
    if not retrieval.is_grounded:
        fallback_answer, recommendations, offered_magnet = _build_fallback_reply(
            query, resolved_catalog, offer_lead_magnet=offer_lead_magnet
        )
        return GenerationOutcome(
            answer=fallback_answer,
            status=retrieval.status,
            grounded=False,
            model=cfg.gemini_model,
            recommendations=recommendations,
            lead_magnet_offered=offered_magnet,
            lead_magnet_title=resolved_catalog.lead_magnet.title if offered_magnet else None,
            lead_magnet_description=(
                resolved_catalog.lead_magnet.description if offered_magnet else None
            ),
        )

    # Крок 4: Контекст надійний (SUFFICIENT) — формуємо промпт і викликаємо Gemini API.
    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=build_user_prompt(query, retrieval.hits)),
    ]

    try:
        resolved_llm = llm if llm is not None else get_gemini_llm(cfg)
        raw_response = resolved_llm.invoke(messages)
        answer_text = _extract_response_text(getattr(raw_response, "content", raw_response))
        if not answer_text:
            raise ValueError("Gemini returned an empty response.")
    except Exception as exc:
        # Якщо впав або не налаштований Gemini API — НЕ маскуємо це під NO_CONTEXT!
        logger.exception("Gemini generation failed: %s", exc)
        return GenerationOutcome(
            answer=(
                "I'm temporarily unable to generate a response due to a technical issue. "
                "Please try again in a moment."
            ),
            status=RetrievalStatus.TECHNICAL_ERROR,
            grounded=False,
            model=cfg.gemini_model,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )

    sources = _deduplicate_sources(retrieval.hits)
    source_ids = {src.source_id for src in sources}
    supporting_entries = resolved_catalog.recommend(
        query,
        max_items=3,
        exclude_source_ids=source_ids,
        allowed_content_types=SUPPORTING_CONTENT_TYPES,
    )

    return GenerationOutcome(
        answer=answer_text,
        status=RetrievalStatus.SUFFICIENT,
        grounded=True,
        model=cfg.gemini_model,
        sources=sources,
        recommendations=_catalog_to_citations(supporting_entries),
    )
