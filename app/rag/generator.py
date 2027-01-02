"""Stage 5: Grounded RAG generation with Gemini API and safe fallback handling.

Combines Stage 4 retrieval (`retrieve_context`) with Google Gemini generation
(`ChatGoogleGenerativeAI`). Unreliable (`LOW_RELEVANCE`) or empty
(`NO_CONTEXT`) retrieval outcomes are never passed to the LLM; instead they use
the verified `FallbackCatalog` and offer the approved Lead Magnet.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import logging  # Стандартний модуль для запису технічних журналів (логів) та помилок
import time  # Вимірювання тривалості пошуку та генерації LLM у мілісекундах (Stage 9)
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
    best_score: float | None = None
    retrieval_latency_ms: float | None = None
    llm_latency_ms: float | None = None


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


def _recommend_pure_relevance(
    query: str,
    retrieval: RetrievalOutcome,
    catalog: FallbackCatalog,
    *,
    exclude_source_ids: set[str] | None = None,
    max_items: int = 3,
) -> list[SourceCitation]:
    """Формує до `max_items` рекомендацій виключно за релевантністю (без поділу на категорії).

    Спочатку беремо унікальні документи з векторного пошуку (за спаданням score),
    а якщо їх менше ніж `max_items` — доповнюємо з каталогу за релевантністю запиту.
    """
    excluded = set(exclude_source_ids or set())
    by_source: dict[str, SourceCitation] = {}

    for hit in retrieval.hits + retrieval.below_threshold_hits:
        if hit.source_id in excluded:
            continue
        existing = by_source.get(hit.source_id)
        if existing is None or (existing.score or 0.0) < hit.score:
            by_source[hit.source_id] = SourceCitation(
                title=hit.document_title,
                url=hit.url,
                content_type=hit.content_type,
                score=round(hit.score, 4),
                source_id=hit.source_id,
            )

    ranked = sorted(by_source.values(), key=lambda c: -(c.score or 0.0))[:max_items]
    if len(ranked) < max_items:
        used_ids = excluded | {c.source_id for c in ranked if c.source_id}
        extra_entries = catalog.recommend_by_relevance(
            query,
            max_items=max_items - len(ranked),
            exclude_source_ids=used_ids,
        )
        ranked.extend(_catalog_to_citations(extra_entries))

    return ranked[:max_items]


def _build_off_topic_reply() -> str:
    """Відповідь «бот-радара» для запитів, що зовсім не стосуються тематики DATAFOREST."""
    return (
        "Our bot radar 📡 detected an off-topic signal! "
        "Let's get back to Data Engineering, AI Services, and Software & Cloud — "
        "what challenge can we help you solve?"
    )


def _build_low_relevance_reply(
    query: str,
    retrieval: RetrievalOutcome,
    catalog: FallbackCatalog,
    *,
    offer_lead_magnet: bool = True,
) -> tuple[str, list[SourceCitation], bool]:
    """Формує відповідь для суміжних, але недостатньо покритих базою питань (Calendly CTA + чиста релевантність)."""
    recommendations = _recommend_pure_relevance(query, retrieval, catalog, max_items=3)
    lead_magnet = catalog.lead_magnet

    lines: list[str] = [
        "Your interest goes beyond what fits in this small corner chat window. "
        "Let's discuss it live — you can book a 30-minute call here: "
        "[Book a call on Calendly](https://calendly.com/dataforestai/letstalk)."
    ]

    should_offer_magnet = offer_lead_magnet and bool(recommendations)
    if should_offer_magnet:
        lines.append("")
        lines.append(
            "If you'd like a quick overview of how common business and data challenges map to "
            f"our capabilities, I can also share our **{lead_magnet.title}**!"
        )
    return "\n".join(lines), recommendations, should_offer_magnet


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
            "If you'd like a quick overview of how common business and data challenges map to "
            f"our capabilities, I can also share our **{lead_magnet.title}**!"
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
    t_retrieval = time.perf_counter()
    retrieval: RetrievalOutcome = retrieve_context(
        query,
        vector_store=vector_store,
        content_type=content_type,
        service_category=service_category,
        settings=cfg,
    )
    retrieval_ms = round((time.perf_counter() - t_retrieval) * 1000.0, 2)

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
            best_score=retrieval.best_score,
            retrieval_latency_ms=retrieval_ms,
        )

    # Крок 3: Якщо запит зовсім не по темі (OFF_TOPIC) — спрацьовує бот-радар (без LLM, без рекомендацій, без магніту).
    if retrieval.status == RetrievalStatus.OFF_TOPIC:
        return GenerationOutcome(
            answer=_build_off_topic_reply(),
            status=RetrievalStatus.OFF_TOPIC,
            grounded=False,
            model=cfg.gemini_model,
            best_score=retrieval.best_score,
            retrieval_latency_ms=retrieval_ms,
        )

    # Крок 4: Якщо тема суміжна, але не дотягла до порогу (LOW_RELEVANCE) — пропонуємо Calendly та релевантні матеріали.
    if retrieval.status == RetrievalStatus.LOW_RELEVANCE:
        fallback_answer, recommendations, offered_magnet = _build_low_relevance_reply(
            query, retrieval, resolved_catalog, offer_lead_magnet=offer_lead_magnet
        )
        return GenerationOutcome(
            answer=fallback_answer,
            status=RetrievalStatus.LOW_RELEVANCE,
            grounded=False,
            model=cfg.gemini_model,
            recommendations=recommendations,
            lead_magnet_offered=offered_magnet,
            lead_magnet_title=resolved_catalog.lead_magnet.title if offered_magnet else None,
            lead_magnet_description=(
                resolved_catalog.lead_magnet.description if offered_magnet else None
            ),
            best_score=retrieval.best_score,
            retrieval_latency_ms=retrieval_ms,
        )

    # Крок 5: Якщо база повернула порожній результат (NO_CONTEXT) — працюємо через перевірений fallback-каталог.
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
            best_score=retrieval.best_score,
            retrieval_latency_ms=retrieval_ms,
        )

    # Крок 4: Контекст надійний (SUFFICIENT) — формуємо промпт і викликаємо Gemini API.
    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=build_user_prompt(query, retrieval.hits)),
    ]

    t_llm = time.perf_counter()
    try:
        resolved_llm = llm if llm is not None else get_gemini_llm(cfg)
        raw_response = resolved_llm.invoke(messages)
        answer_text = _extract_response_text(getattr(raw_response, "content", raw_response))
        if not answer_text:
            raise ValueError("Gemini returned an empty response.")
    except Exception as exc:
        llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 2)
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
            best_score=retrieval.best_score,
            retrieval_latency_ms=retrieval_ms,
            llm_latency_ms=llm_ms,
        )
    llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 2)

    sources = _deduplicate_sources(retrieval.hits)
    # Рекомендації будуємо виключно за релевантністю (до 4 документів без жорсткого поділу на категорії).
    # Щоб не повторювати головне джерело відповіді, виключаємо лише перший (найсильніший) source_id.
    primary_source_ids = {sources[0].source_id} if sources and sources[0].source_id else set()
    recommendations = _recommend_pure_relevance(
        query,
        retrieval,
        resolved_catalog,
        exclude_source_ids=primary_source_ids,
        max_items=3,
    )

    return GenerationOutcome(
        answer=answer_text,
        status=RetrievalStatus.SUFFICIENT,
        grounded=True,
        model=cfg.gemini_model,
        sources=sources,
        recommendations=recommendations,
        best_score=retrieval.best_score,
        retrieval_latency_ms=retrieval_ms,
        llm_latency_ms=llm_ms,
    )
