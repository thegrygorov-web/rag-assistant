"""Stage 4: Grounded retrieval layer with explicit status separation.

Separates vector search outcomes into four explicit statuses required by the
conversation state machine and analytics pipeline:
- ``SUFFICIENT``: At least one chunk meets ``similarity_threshold``.
- ``LOW_RELEVANCE``: Qdrant returned candidates, but all scored below threshold.
  ``hits`` is kept empty so downstream generation never uses unreliable context.
- ``NO_CONTEXT``: Qdrant returned zero candidates (e.g. empty index or filter miss).
- ``TECHNICAL_ERROR``: Vector store or embedding call failed (never masked as
  ``NO_CONTEXT``).
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import logging  # Стандартний модуль для запису технічних журналів (логів) та помилок
from dataclasses import dataclass, field  # Зручний спосіб створювати прості контейнери для даних (без зайвого коду)
from enum import Enum  # Дозволяє задати фіксований список дозволених статусів (щоб не було описок)

from langchain_qdrant import QdrantVectorStore  # Місток між LangChain і векторною базою Qdrant для пошуку за змістом

# Наші власні модулі з цього ж проєкту:
from app.config import Settings, get_settings  # Налаштування програми (пороги, шляхи, ключі з .env)
from app.rag.vectorstore import SearchResult, search_similar  # Функція пошуку схожих фрагментів у Qdrant

logger = logging.getLogger(__name__)


class RetrievalStatus(str, Enum):
    """Можливі підсумки пошуку в базі знань (щоб бот знав, як реагувати далі)."""

    SUFFICIENT = "SUFFICIENT"          # Знайдено надійні тексти вище порогу довіри
    LOW_RELEVANCE = "LOW_RELEVANCE"    # Тема близька до IT/бізнесу, але за межами нашої БД (Calendly)
    OFF_TOPIC = "OFF_TOPIC"            # Повне відхилення від теми (спрацьовує бот-радар)
    NO_CONTEXT = "NO_CONTEXT"          # У базі взагалі нічого не знайшлося
    TECHNICAL_ERROR = "TECHNICAL_ERROR"  # Стався технічний збій (напр., база не відповідає)


@dataclass
class RetrievalOutcome:
    """Упакований результат пошуку: статус, знайдені фрагменти та технічні деталі для логів."""

    status: RetrievalStatus
    query: str
    top_k: int
    similarity_threshold: float
    # Сюди потрапляють ЛИШЕ надійні фрагменти (оцінка >= порогу), які можна давати AI для відповіді.
    hits: list[SearchResult] = field(default_factory=list)
    # Сюди складаємо слабкі фрагменти (нижче порогу) — тільки для нашого аналізу, не для відповіді клієнту.
    below_threshold_hits: list[SearchResult] = field(default_factory=list)
    # Найвища оцінка серед усіх знайдених фрагментів (корисно для налаштування порогу).
    best_score: float | None = None
    raw_hits_count: int = 0
    error_type: str | None = None
    error_message: str | None = None

    @property
    def is_grounded(self) -> bool:
        """Повертає True лише тоді, коли є надійні тексти, на які можна спиратися у відповіді."""
        return self.status == RetrievalStatus.SUFFICIENT and len(self.hits) > 0


def retrieve_context(
    query: str,
    *,
    vector_store: QdrantVectorStore,
    top_k: int | None = None,
    similarity_threshold: float | None = None,
    off_topic_threshold: float | None = None,
    content_type: str | None = None,
    service_category: str | None = None,
    settings: Settings | None = None,
) -> RetrievalOutcome:
    """Retrieve top-K chunks and classify outcome as SUFFICIENT / LOW_RELEVANCE / NO_CONTEXT / TECHNICAL_ERROR.

    We intentionally query Qdrant without a server-side ``score_threshold`` and
    apply the threshold in Python. Doing so preserves ``best_score`` and
    ``raw_hits_count`` so ``LOW_RELEVANCE`` can be distinguished from ``NO_CONTEXT``
    and logged for threshold calibration.
    """
    # Якщо параметри не передані явно — беремо значення за замовчуванням із конфігурації (.env / config.py).
    cfg = settings or get_settings()
    resolved_top_k = top_k if top_k is not None else cfg.retrieval_top_k
    resolved_threshold = (
        similarity_threshold
        if similarity_threshold is not None
        else cfg.similarity_threshold
    )
    resolved_off_topic = (
        off_topic_threshold
        if off_topic_threshold is not None
        else cfg.off_topic_threshold
    )

    # Перевіряємо, що налаштування адекватні, ще до звернення до бази.
    if resolved_top_k <= 0:
        raise ValueError(f"top_k must be positive, got {resolved_top_k}")
    if not 0.0 <= resolved_threshold <= 1.0:
        raise ValueError(
            f"similarity_threshold must be in [0.0, 1.0], got {resolved_threshold}"
        )
    if not 0.0 <= resolved_off_topic <= resolved_threshold:
        raise ValueError(
            f"off_topic_threshold must be in [0.0, {resolved_threshold}], got {resolved_off_topic}"
        )

    # Якщо користувач надіслав порожній рядок або самі пробіли — одразу повертаємо NO_CONTEXT,
    # щоб не витрачати час на пошук у базі.
    cleaned_query = query.strip()
    if not cleaned_query:
        return RetrievalOutcome(
            status=RetrievalStatus.NO_CONTEXT,
            query=query,
            top_k=resolved_top_k,
            similarity_threshold=resolved_threshold,
        )

    # Шукаємо в Qdrant БЕЗ порогу (score_threshold=None), щоб отримати всі top_k кандидатів
    # і вже тут, у Python, зрозуміти різницю між "нічого нема" (NO_CONTEXT) та "знайшлося, але слабко" (LOW_RELEVANCE).
    try:
        raw_hits = search_similar(
            cleaned_query,
            vector_store=vector_store,
            top_k=resolved_top_k,
            score_threshold=None,
            content_type=content_type,
            service_category=service_category,
        )
    except Exception as exc:
        # Якщо база впала чи стався збій — НЕ приховуємо це як NO_CONTEXT, а чесно фіксуємо TECHNICAL_ERROR.
        logger.exception("Retrieval failed due to technical error: %s", exc)
        return RetrievalOutcome(
            status=RetrievalStatus.TECHNICAL_ERROR,
            query=cleaned_query,
            top_k=resolved_top_k,
            similarity_threshold=resolved_threshold,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )

    # Сценарій 1: база повернула порожній список (наприклад, фільтр відсіяв усі документи).
    if not raw_hits:
        return RetrievalOutcome(
            status=RetrievalStatus.NO_CONTEXT,
            query=cleaned_query,
            top_k=resolved_top_k,
            similarity_threshold=resolved_threshold,
            best_score=None,
            raw_hits_count=0,
        )

    # Розділяємо знайдені фрагменти на два кошики: ті, що пройшли поріг довіри, і ті, що нижче нього.
    best_score = max(hit.score for hit in raw_hits)
    accepted = [hit for hit in raw_hits if hit.score >= resolved_threshold]
    rejected = [hit for hit in raw_hits if hit.score < resolved_threshold]

    # Сценарій 2: кандидати є, але жоден не дотягнув до порогу довіри.
    # Розділяємо на OFF_TOPIC (< off_topic_threshold) та LOW_RELEVANCE (>= off_topic_threshold).
    if not accepted:
        status = (
            RetrievalStatus.OFF_TOPIC
            if best_score < resolved_off_topic
            else RetrievalStatus.LOW_RELEVANCE
        )
        return RetrievalOutcome(
            status=status,
            query=cleaned_query,
            top_k=resolved_top_k,
            similarity_threshold=resolved_threshold,
            hits=[],
            below_threshold_hits=rejected,
            best_score=best_score,
            raw_hits_count=len(raw_hits),
        )

    # Сценарій 3: є надійні фрагменти вище порогу — можна відповідати на їх основі.
    return RetrievalOutcome(
        status=RetrievalStatus.SUFFICIENT,
        query=cleaned_query,
        top_k=resolved_top_k,
        similarity_threshold=resolved_threshold,
        hits=accepted,
        below_threshold_hits=rejected,
        best_score=best_score,
        raw_hits_count=len(raw_hits),
    )
