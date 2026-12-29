"""Stage 8.5 tests: Two-tier fallback (Calendly vs Bot-Radar), pure relevance, soft funnel, and widget UX."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.api.routes import get_llm_dep, get_session_service_dep, get_vector_store_dep
from app.config import Settings
from app.main import app
from app.rag.catalog import CatalogEntry, FallbackCatalog
from app.rag.generator import generate_rag_reply
from app.rag.retriever import RetrievalStatus, retrieve_context
from app.sessions.repository import MessageRepository, SessionRepository, SQLiteDatabase
from app.sessions.service import SessionService
from app.sessions.state_machine import SessionState


class _StubVectorStore:
    def __init__(self, results: list[tuple[Document, float]]) -> None:
        self._results = results

    def similarity_search_with_score(
        self, query: str, k: int = 5, filter: object = None, score_threshold=None
    ) -> list[tuple[Document, float]]:
        return self._results[:k]


class _StubLLM:
    def __init__(self, content: str = "Grounded DATAFOREST answer.") -> None:
        self.content = content
        self.calls = 0

    def invoke(self, messages: object) -> object:
        self.calls += 1
        return type("Resp", (), {"content": self.content})()


def _make_doc(source_id: str, title: str, content_type: str) -> Document:
    return Document(
        page_content=f"Content for {title}.",
        metadata={
            "chunk_id": f"{source_id}__0",
            "source_id": source_id,
            "document_title": title,
            "content_type": content_type,
            "service_category": "data_engineering",
            "section_path": "Overview",
            "url": f"https://dataforest.ai/{source_id}",
        },
    )


def test_retriever_distinguishes_off_topic_and_low_relevance() -> None:
    doc = _make_doc("svc-1", "Data Engineering Service", "service_page")

    off_topic = retrieve_context(
        "What is the weather in Tokyo?",
        vector_store=_StubVectorStore([(doc, 0.38)]),
        similarity_threshold=0.74,
        off_topic_threshold=0.55,
    )
    assert off_topic.status == RetrievalStatus.OFF_TOPIC
    assert off_topic.hits == []

    low_rel = retrieve_context(
        "Do you integrate with SAP S/4HANA?",
        vector_store=_StubVectorStore([(doc, 0.65)]),
        similarity_threshold=0.74,
        off_topic_threshold=0.55,
    )
    assert low_rel.status == RetrievalStatus.LOW_RELEVANCE
    assert low_rel.hits == []


def test_off_topic_triggers_bot_radar_without_llm_or_magnet() -> None:
    doc = _make_doc("svc-1", "Data Engineering Service", "service_page")
    llm = _StubLLM()
    outcome = generate_rag_reply(
        "Tell me a borscht recipe",
        vector_store=_StubVectorStore([(doc, 0.32)]),
        llm=llm,
    )

    assert outcome.status == RetrievalStatus.OFF_TOPIC
    assert outcome.grounded is False
    assert llm.calls == 0
    assert "radar" in outcome.answer.lower()
    assert outcome.recommendations == []
    assert outcome.lead_magnet_offered is False


def test_low_relevance_offers_calendly_and_pure_relevance_recommendations() -> None:
    article_doc = _make_doc("art-1", "Blog: Data Integration", "article")
    case_doc = _make_doc("case-1", "Manufacturing Data Case", "case_study")
    svc_doc = _make_doc("svc-1", "Data Engineering Service", "service_page")

    outcome = generate_rag_reply(
        "Can you migrate legacy SAP data?",
        vector_store=_StubVectorStore(
            [
                (article_doc, 0.69),
                (case_doc, 0.64),
                (svc_doc, 0.60),
            ]
        ),
        llm=_StubLLM(),
    )

    assert outcome.status == RetrievalStatus.LOW_RELEVANCE
    assert "https://calendly.com/dataforestai/letstalk" in outcome.answer
    assert [r.source_id for r in outcome.recommendations[:3]] == [
        "art-1",
        "case-1",
        "svc-1",
    ]


def test_catalog_recommend_by_relevance_ignores_category_hierarchy() -> None:
    entries = [
        CatalogEntry(
            source_id="svc_general",
            title="General Cloud Service",
            content_type="service_page",
            service_category="devops",
            url="https://dataforest.ai/cloud",
            description="Cloud infrastructure and deployment.",
        ),
        CatalogEntry(
            source_id="art_rag",
            title="Chunking in RAG Applications",
            content_type="article",
            service_category="generative_ai",
            url="https://dataforest.ai/blog/rag-chunking",
            description="RAG chunking and vector search optimization.",
        ),
    ]
    catalog = FallbackCatalog(entries=entries)
    ranked = catalog.recommend_by_relevance("RAG chunking", max_items=4)
    assert len(ranked) == 1
    assert ranked[0].source_id == "art_rag"


def test_soft_funnel_offers_lead_magnet_on_third_turn_without_locking(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "soft_funnel.db")
    settings = Settings(sqlite_db_path=str(tmp_path / "soft_funnel.db"), soft_funnel_turn=3)
    service = SessionService(
        SessionRepository(db),
        MessageRepository(db),
        settings=settings,
    )

    doc = _make_doc("svc-ai", "Generative AI Service", "service_page")
    vs = _StubVectorStore([(doc, 0.89)])
    llm = _StubLLM("DATAFOREST builds custom AI agents.")

    app.dependency_overrides[get_session_service_dep] = lambda: service
    app.dependency_overrides[get_vector_store_dep] = lambda: vs
    app.dependency_overrides[get_llm_dep] = lambda: llm

    try:
        client = TestClient(app)
        # Turn 1: no lead magnet yet
        r1 = client.post("/chat", json={"message": "Do you build AI agents?"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["lead_magnet_offer"] is None
        sid = d1["session_id"]

        # Turn 2: still exploring, no lead magnet yet
        r2 = client.post(
            "/chat",
            json={"session_id": sid, "message": "How do you handle data pipelines?"},
        )
        assert r2.status_code == 200
        assert r2.json()["lead_magnet_offer"] is None

        # Turn 3: soft funnel triggers lead magnet offer, state stays WAITING_FOR_INPUT
        r3 = client.post(
            "/chat",
            json={"session_id": sid, "message": "What about security and NDA?"},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["lead_magnet_offer"] is not None
        assert d3["state"] == SessionState.WAITING_FOR_INPUT.value
    finally:
        app.dependency_overrides.clear()


def test_widget_serves_client_language_buttons_and_mobile_css() -> None:
    client = TestClient(app)
    js_resp = client.get("/static/widget.js")
    assert js_resp.status_code == 200
    assert "We have data problems" in js_resp.text
    assert "We want AI, but it's not working" in js_resp.text
    assert "Explore next" in js_resp.text
    assert "df-bubble--radar" in js_resp.text

    css_resp = client.get("/static/widget.css")
    assert css_resp.status_code == 200
    assert "@media (max-width: 480px)" in css_resp.text
    assert "font-size: 16px;" in css_resp.text
