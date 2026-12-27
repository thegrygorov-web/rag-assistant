"""Stage 5 tests for prompts, fallback catalog, and grounded RAG generation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.documents import Document

from app.config import Settings
from app.rag.catalog import CatalogEntry, FallbackCatalog
from app.rag.generator import generate_rag_reply
from app.rag.prompts import SYSTEM_PROMPT, build_user_prompt
from app.rag.retriever import RetrievalStatus
from app.rag.vectorstore import SearchResult


class FakeVectorStore:
    """Minimal vector store stub returning scripted (Document, score) results."""

    def __init__(self, results=None, error: Exception | None = None) -> None:
        self._results = results or []
        self._error = error

    def similarity_search_with_score(
        self, query: str, k: int = 5, filter=None, score_threshold=None
    ):
        if self._error is not None:
            raise self._error
        return self._results[:k]


class FakeLLM:
    """Minimal LLM stub that records invocations and returns scripted content."""

    def __init__(self, content=None, error: Exception | None = None) -> None:
        self.content = content
        self.error = error
        self.calls: list[list] = []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(content=self.content)


def _doc(
    source_id: str,
    title: str,
    text: str,
    *,
    content_type: str = "service_page",
    url: str | None = "https://dataforest.ai/services/data-engineering",
    section_path: str = "Overview",
) -> Document:
    return Document(
        page_content=text,
        metadata={
            "chunk_id": f"{source_id}__0",
            "source_id": source_id,
            "document_title": title,
            "content_type": content_type,
            "service_category": "data_engineering",
            "section_path": section_path,
            "url": url,
        },
    )


def _catalog() -> FallbackCatalog:
    return FallbackCatalog(
        entries=[
            CatalogEntry(
                source_id="art-rag",
                title="RAG Architecture Guide",
                content_type="article",
                service_category="generative_ai",
                url="https://dataforest.ai/blog/rag-guide",
                tags=("rag", "llm", "knowledge"),
            ),
            CatalogEntry(
                source_id="svc-data-eng",
                title="Data Engineering Services",
                content_type="service_page",
                service_category="data_engineering",
                url="https://dataforest.ai/services/data-engineering",
                tags=("etl", "pipelines", "warehouse"),
            ),
            CatalogEntry(
                source_id="case-retail",
                title="Retail Demand Forecasting Case Study",
                content_type="case_study",
                service_category="data_science",
                url="https://dataforest.ai/cases/retail-forecasting",
                tags=("forecasting", "demand", "retail"),
            ),
        ]
    )


def test_build_user_prompt_includes_sources_and_query() -> None:
    hit = SearchResult(
        chunk_id="c1",
        source_id="svc-data-eng",
        document_title="Data Engineering Services",
        content_type="service_page",
        service_category="data_engineering",
        section_path="Capabilities",
        url="https://dataforest.ai/services/data-engineering",
        text="We build automated ETL pipelines and cloud data warehouses.",
        score=0.86,
        retrieval_text="We build automated ETL pipelines and cloud data warehouses.",
        metadata={},
    )
    prompt = build_user_prompt("Do you build ETL pipelines?", [hit])

    assert "Data Engineering Services" in prompt
    assert "https://dataforest.ai/services/data-engineering" in prompt
    assert "Capabilities" in prompt
    assert "We build automated ETL pipelines" in prompt
    assert "Do you build ETL pipelines?" in prompt
    assert "FIRST-PERSON COMPANY VOICE" in SYSTEM_PROMPT
    assert "ENGLISH ONLY" in SYSTEM_PROMPT


def test_fallback_catalog_from_chunks_file_and_recommend(tmp_path: Path) -> None:
    chunks_file = tmp_path / "chunks.jsonl"
    records = [
        {
            "source_id": "art-1",
            "document_title": "AI Agents Article",
            "content_type": "article",
            "service_category": "generative_ai",
            "url": "https://dataforest.ai/blog/ai-agents",
            "metadata": {"tags": ["agents", "automation"]},
        },
        {
            "source_id": "svc-1",
            "document_title": "Data Engineering Services",
            "content_type": "service_page",
            "service_category": "data_engineering",
            "url": "https://dataforest.ai/services/data-engineering",
            "metadata": {"tags": ["pipelines", "etl", "warehouse"]},
        },
        {
            "source_id": "svc-1",
            "document_title": "Data Engineering Services",
            "content_type": "service_page",
            "service_category": "data_engineering",
            "url": "https://dataforest.ai/services/data-engineering",
            "metadata": {"tags": ["pipelines"]},
        },
    ]
    chunks_file.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    catalog = FallbackCatalog.from_chunks_file(chunks_file)
    assert [e.source_id for e in catalog.entries] == ["svc-1", "art-1"]

    recs = catalog.recommend("We need automated ETL pipelines", max_items=3)
    assert len(recs) == 1
    assert recs[0].source_id == "svc-1"

    assert catalog.recommend("chocolate cake recipe") == []


def test_generate_rag_reply_sufficient_calls_llm_and_deduplicates_sources() -> None:
    settings = Settings(similarity_threshold=0.74, retrieval_top_k=5, gemini_model="gemini-3.1-flash-lite")
    store = FakeVectorStore(
        results=[
            (_doc("svc-1", "Engagement Models", "Dedicated Team and Time & Material."), 0.89),
            (_doc("svc-1", "Engagement Models", "Fixed Price for well-defined scopes.", section_path="Models"), 0.81),
            (_doc("svc-2", "Other", "Weak match."), 0.50),
        ]
    )
    llm = FakeLLM(
        content=[{"type": "text", "text": "DATAFOREST offers Dedicated Team, Time & Material, and Fixed Price models."}]
    )

    outcome = generate_rag_reply(
        "What engagement models do you offer?",
        vector_store=store,
        llm=llm,
        catalog=_catalog(),
        settings=settings,
    )

    assert outcome.status == RetrievalStatus.SUFFICIENT
    assert outcome.grounded is True
    assert "Dedicated Team" in outcome.answer
    assert len(llm.calls) == 1
    assert len(outcome.sources) == 1
    assert outcome.sources[0].source_id == "svc-1"
    assert outcome.sources[0].score == 0.89
    assert outcome.lead_magnet_offered is False


def test_generate_rag_reply_low_relevance_skips_llm_and_offers_fallback() -> None:
    settings = Settings(similarity_threshold=0.74, retrieval_top_k=5)
    store = FakeVectorStore(
        results=[(_doc("svc-data-eng", "Data Engineering Services", "ETL pipelines"), 0.60)]
    )
    llm = FakeLLM(content="Should never be called")

    outcome = generate_rag_reply(
        "How do you handle ETL pipelines and demand forecasting?",
        vector_store=store,
        llm=llm,
        catalog=_catalog(),
        settings=settings,
    )

    assert outcome.status == RetrievalStatus.LOW_RELEVANCE
    assert outcome.grounded is False
    assert len(llm.calls) == 0
    assert len(outcome.recommendations) >= 1
    assert outcome.lead_magnet_offered is True
    assert outcome.lead_magnet_title == "DATAFOREST Need-to-Solution Phrasebook"


def test_generate_rag_reply_no_context_skips_llm() -> None:
    settings = Settings(similarity_threshold=0.74, retrieval_top_k=5)
    store = FakeVectorStore(results=[])
    llm = FakeLLM(content="Should never be called")

    outcome = generate_rag_reply(
        "Can you book a flight to Paris?",
        vector_store=store,
        llm=llm,
        catalog=_catalog(),
        settings=settings,
    )

    assert outcome.status == RetrievalStatus.NO_CONTEXT
    assert outcome.grounded is False
    assert len(llm.calls) == 0
    assert outcome.recommendations == []
    assert "calendly.com/dataforestai/letstalk" in outcome.answer
    assert outcome.lead_magnet_offered is False


def test_generate_rag_reply_surfaces_retriever_technical_error() -> None:
    store = FakeVectorStore(error=RuntimeError("Qdrant connection failed"))
    llm = FakeLLM(content="Should never be called")

    outcome = generate_rag_reply(
        "What services do you offer?",
        vector_store=store,
        llm=llm,
        catalog=_catalog(),
    )

    assert outcome.status == RetrievalStatus.TECHNICAL_ERROR
    assert outcome.grounded is False
    assert outcome.error_type == "RuntimeError"
    assert len(llm.calls) == 0
    assert outcome.lead_magnet_offered is False


def test_generate_rag_reply_surfaces_llm_error_as_technical_error() -> None:
    settings = Settings(similarity_threshold=0.74, retrieval_top_k=5)
    store = FakeVectorStore(
        results=[(_doc("svc-1", "Engagement Models", "Dedicated Team."), 0.90)]
    )
    llm = FakeLLM(error=ConnectionError("Gemini API unreachable"))

    outcome = generate_rag_reply(
        "What engagement models do you offer?",
        vector_store=store,
        llm=llm,
        catalog=_catalog(),
        settings=settings,
    )

    assert outcome.status == RetrievalStatus.TECHNICAL_ERROR
    assert outcome.grounded is False
    assert outcome.error_type == "ConnectionError"
    assert outcome.lead_magnet_offered is False
