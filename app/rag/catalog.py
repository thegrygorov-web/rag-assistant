"""Stage 5: Verified fallback catalog and Lead Magnet metadata.

Builds a structured catalog of DATAFOREST services, solutions, case studies,
and articles directly from the prepared knowledge base (`chunks.jsonl`) so the
assistant never invents non-existent offerings or URLs during fallback.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import json  # Стандартний модуль для читання формату JSON / JSONL (рядок за рядком)
import re  # Регулярні вирази для простого розбиття тексту на ключові слова
from dataclasses import dataclass, field  # Зручні контейнери для зберігання записів каталогу
from pathlib import Path  # Безпечна робота зі шляхами до файлів на Windows / Linux / macOS

from app.rag.vectorstore import DEFAULT_CHUNKS_PATH  # Шлях за замовчуванням до підготовлених чанків

# Порядок пріоритету рекомендацій із правил проєкту (PROJECT_CONTEXT.md):
# спочатку сервіси й рішення -> далі кейси -> далі статті -> загальна документація.
CONTENT_TYPE_PRIORITY: dict[str, int] = {
    "service_page": 0,
    "solution_page": 1,
    "case_study": 2,
    "article": 3,
    "documentation": 4,
}

# Верхній шар: основні послуги та рішення; нижній шар: підкріплюючі кейси та статті.
PRIMARY_CONTENT_TYPES: frozenset[str] = frozenset({"service_page", "solution_page"})
SUPPORTING_CONTENT_TYPES: frozenset[str] = frozenset({"case_study", "article"})

# Невеликий список поширених службових слів англійською, які не допомагають у підборі теми.
_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "also", "an", "and", "any", "are", "as", "at", "be", "but", "by",
        "can", "could", "do", "does", "find", "for", "from", "get", "give",
        "have", "help", "how", "i", "if", "in", "into", "is", "it", "just",
        "know", "like", "looking", "make", "many", "me", "more", "much", "my",
        "need", "of", "on", "or", "our", "please", "should", "some", "tell",
        "that", "the", "their", "them", "they", "this", "to", "us", "want",
        "we", "what", "when", "where", "which", "who", "why", "will", "with",
        "would", "you", "your",
    }
)


@dataclass(frozen=True)
class CatalogEntry:
    """Один перевірений документ DATAFOREST (послуга, рішення, кейс або стаття)."""

    source_id: str
    title: str
    content_type: str
    service_category: str
    url: str | None
    description: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)
    industry: tuple[str, ...] = field(default_factory=tuple)
    solution_areas: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class LeadMagnetInfo:
    """Опис Lead Magnet, який бот пропонує користувачу в кінці fallback-сценарію."""

    title: str
    description: str
    file_path: Path


# Затверджений Lead Magnet (DATAFOREST Need-to-Solution Phrasebook).
DEFAULT_LEAD_MAGNET = LeadMagnetInfo(
    title="DATAFOREST Need-to-Solution Phrasebook",
    description=(
        "A 1-page cheat sheet translating 20 common data challenges from English "
        "into the DATAFOREST services."
    ),
    file_path=Path("resources/lead_magnets/pain_to_solution_guide.md"),
)


def _tokenize(text: str) -> set[str]:
    """Розбиває текст на набір значущих слів у нижньому регістрі для простого пошуку."""
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {tok for tok in tokens if len(tok) > 1 and tok not in _STOPWORDS}


class FallbackCatalog:
    """Каталог перевірених сторінок DATAFOREST для безпечних рекомендацій без фантазування."""

    def __init__(
        self,
        entries: list[CatalogEntry],
        lead_magnet: LeadMagnetInfo = DEFAULT_LEAD_MAGNET,
    ) -> None:
        self.entries = entries
        self.lead_magnet = lead_magnet
        # Заздалегідь готуємо набір ключових слів для кожного запису, щоб підбір працював миттєво.
        self._entry_tokens: dict[str, set[str]] = {
            entry.source_id: _tokenize(
                " ".join(
                    [
                        entry.title,
                        entry.service_category.replace("_", " "),
                        entry.description,
                        " ".join(entry.tags),
                        " ".join(entry.industry),
                        " ".join(entry.solution_areas),
                    ]
                )
            )
            for entry in entries
        }

    @classmethod
    def from_chunks_file(
        cls,
        chunks_path: Path = DEFAULT_CHUNKS_PATH,
        lead_magnet: LeadMagnetInfo = DEFAULT_LEAD_MAGNET,
    ) -> "FallbackCatalog":
        """Збирає унікальний каталог документів з підготовленого файлу `chunks.jsonl`."""
        if not chunks_path.exists():
            return cls(entries=[], lead_magnet=lead_magnet)

        seen: dict[str, CatalogEntry] = {}
        with chunks_path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                record = json.loads(line)
                source_id = str(record.get("source_id") or "")
                if not source_id or source_id in seen:
                    continue

                meta = record.get("metadata") or {}
                seen[source_id] = CatalogEntry(
                    source_id=source_id,
                    title=str(record.get("document_title") or source_id),
                    content_type=str(record.get("content_type") or "documentation"),
                    service_category=str(record.get("service_category") or "general"),
                    url=record.get("url"),
                    description=str(meta.get("description") or ""),
                    tags=tuple(str(t) for t in (meta.get("tags") or [])),
                    industry=tuple(str(i) for i in (meta.get("industry") or [])),
                    solution_areas=tuple(
                        str(s) for s in (meta.get("solution_areas") or [])
                    ),
                )

        # Сортуємо каталог за канонічним порядком (послуги -> рішення -> кейси -> статті).
        ordered_entries = sorted(
            seen.values(),
            key=lambda e: (CONTENT_TYPE_PRIORITY.get(e.content_type, 99), e.title.lower()),
        )
        return cls(entries=ordered_entries, lead_magnet=lead_magnet)

    def recommend(
        self,
        query: str,
        *,
        max_items: int = 3,
        exclude_source_ids: set[str] | None = None,
        allowed_content_types: set[str] | frozenset[str] | None = None,
    ) -> list[CatalogEntry]:
        """Підбирає до `max_items` релевантних послуг, кейсів або статей за запитом користувача.

        Якщо жодне ключове слово не збіглося (наприклад, питання зовсім не по темі),
        повертає порожній список.
        """
        query_tokens = _tokenize(query)
        if not query_tokens or not self.entries:
            return []

        excluded = exclude_source_ids or set()
        scored: list[tuple[int, int, CatalogEntry]] = []

        for entry in self.entries:
            if entry.source_id in excluded:
                continue
            if allowed_content_types is not None and entry.content_type not in allowed_content_types:
                continue
            entry_tokens = self._entry_tokens.get(entry.source_id, set())
            overlap = len(query_tokens & entry_tokens)
            if overlap == 0:
                continue

            # Додаткова вага, якщо збіглося слово прямо з назви документа (вища точність).
            title_tokens = _tokenize(entry.title)
            title_overlap = len(query_tokens & title_tokens)
            relevance_score = overlap + (title_overlap * 2)
            priority = CONTENT_TYPE_PRIORITY.get(entry.content_type, 99)
            scored.append((relevance_score, -priority, entry))

        # Сортуємо за спаданням релевантності, а при рівності — за канонічним пріоритетом типу.
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

        # Намагаємося показати різноманітні типи (напр. 1 сервіс/рішення + 1 кейс + 1 стаття),
        # зберігаючи рекомендований порядок: service -> solution -> case_study -> article.
        chosen: list[CatalogEntry] = []
        used_types: set[str] = set()
        for _, _, entry in scored:
            if entry.content_type not in used_types:
                chosen.append(entry)
                used_types.add(entry.content_type)
            if len(chosen) >= max_items:
                break

        if len(chosen) < max_items:
            chosen_ids = {c.source_id for c in chosen}
            for _, _, entry in scored:
                if entry.source_id not in chosen_ids:
                    chosen.append(entry)
                    chosen_ids.add(entry.source_id)
                if len(chosen) >= max_items:
                    break

        chosen.sort(
            key=lambda e: (CONTENT_TYPE_PRIORITY.get(e.content_type, 99), e.title.lower())
        )
        return chosen

    def recommend_by_relevance(
        self,
        query: str,
        *,
        max_items: int = 4,
        exclude_source_ids: set[str] | None = None,
    ) -> list[CatalogEntry]:
        """Підбирає до `max_items` матеріалів ВИКЛЮЧНО за релевантністю (без поділу на типи контенту)."""
        query_tokens = _tokenize(query)
        if not query_tokens or not self.entries:
            return []

        excluded = exclude_source_ids or set()
        scored: list[tuple[int, str, CatalogEntry]] = []

        for entry in self.entries:
            if entry.source_id in excluded:
                continue
            entry_tokens = self._entry_tokens.get(entry.source_id, set())
            overlap = len(query_tokens & entry_tokens)
            if overlap == 0:
                continue

            title_tokens = _tokenize(entry.title)
            title_overlap = len(query_tokens & title_tokens)
            relevance_score = overlap + (title_overlap * 2)
            scored.append((relevance_score, entry.title.lower(), entry))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [entry for _, _, entry in scored[:max_items]]

    def recommend_layered(
        self,
        query: str,
        *,
        max_primary: int = 3,
        max_supporting: int = 3,
        exclude_source_ids: set[str] | None = None,
    ) -> tuple[list[CatalogEntry], list[CatalogEntry]]:
        """Розділяє рекомендації на два шари:
        1) Верхній шар: сервіси/рішення (`service_page`, `solution_page`).
        2) Нижній шар: підкріплюючі кейси та статті (`case_study`, `article`).

        Якщо релевантних сервісів/рішень немає, але є кейси/статті — піднімаємо їх у верхній шар.
        """
        primary = self.recommend(
            query,
            max_items=max_primary,
            exclude_source_ids=exclude_source_ids,
            allowed_content_types=PRIMARY_CONTENT_TYPES,
        )
        primary_ids = (exclude_source_ids or set()) | {e.source_id for e in primary}
        supporting = self.recommend(
            query,
            max_items=max_supporting,
            exclude_source_ids=primary_ids,
            allowed_content_types=SUPPORTING_CONTENT_TYPES,
        )

        if not primary and supporting:
            return supporting, []
        return primary, supporting
