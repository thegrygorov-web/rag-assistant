"""Stage 5 API contract tests for `POST /chat`."""

from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.api.routes import (
    get_catalog_dep,
    get_llm_dep,
    get_session_service_dep,
    get_vector_store_dep,
)
from app.config import Settings
from app.main import create_app
from app.rag.catalog import CatalogEntry, FallbackCatalog
from app.sessions.repository import MessageRepository, SessionRepository, SQLiteDatabase
from app.sessions.service import SessionService


class StubVectorStore:
    def __init__(self, results=None, error: Exception | None = None) -> None:
        self._results = results or []
        self._error = error

    def similarity_search_with_score(
        self, query: str, k: int = 5, filter=None, score_threshold=None
    ):
        if self._error is not None:
            raise self._error
        return self._results[:k]


class StubLLM:
    def __init__(self, content: str = "Grounded answer.", error: Exception | None = None) -> None:
        self.content = content
        self.error = error

    def invoke(self, messages):
        if self.error is not None:
            raise self.error
        return SimpleNamespace(content=self.content)


def _stub_catalog() -> FallbackCatalog:
    return FallbackCatalog(
        entries=[
            CatalogEntry(
                source_id="svc-ai",
                title="Generative AI Development Services",
                content_type="service_page",
                service_category="generative_ai",
                url="https://dataforest.ai/services/generative-ai",
                tags=("ai", "agents", "rag"),
            ),
            CatalogEntry(
                source_id="case-ai",
                title="AI Agent Automation Case Study",
                content_type="case_study",
                service_category="generative_ai",
                url="https://dataforest.ai/cases/ai-agent-automation",
                tags=("ai", "agents"),
            ),
        ]
    )


def _make_client(store, llm) -> TestClient:
    app = create_app()
    tmp_dir = Path(tempfile.mkdtemp())
    db = SQLiteDatabase(tmp_dir / "chat_api_test.db")
    session_service = SessionService(
        SessionRepository(db),
        MessageRepository(db),
        settings=Settings(sqlite_db_path=str(tmp_dir / "chat_api_test.db")),
    )
    app.dependency_overrides[get_vector_store_dep] = lambda: store
    app.dependency_overrides[get_catalog_dep] = _stub_catalog
    app.dependency_overrides[get_llm_dep] = lambda: llm
    app.dependency_overrides[get_session_service_dep] = lambda: session_service
    return TestClient(app)


def test_post_chat_returns_grounded_response() -> None:
    doc = Document(
        page_content="DATAFOREST builds custom AI agents and RAG assistants.",
        metadata={
            "chunk_id": "svc-ai__0",
            "source_id": "svc-ai",
            "document_title": "Generative AI Development Services",
            "content_type": "service_page",
            "service_category": "generative_ai",
            "section_path": "Overview",
            "url": "https://dataforest.ai/services/generative-ai",
        },
    )
    client = _make_client(
        StubVectorStore(results=[(doc, 0.88)]),
        StubLLM(content="DATAFOREST builds custom AI agents and RAG assistants."),
    )

    resp = client.post("/chat", json={"message": "Do you build AI agents?"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "SUFFICIENT"
    assert body["grounded"] is True
    assert "AI agents" in body["answer"]
    assert len(body["sources"]) == 1
    assert body["sources"][0]["title"] == "Generative AI Development Services"
    assert body["lead_magnet_offer"] is None
    assert body["error_type"] is None


def test_post_chat_returns_fallback_and_lead_magnet_on_no_context() -> None:
    client = _make_client(StubVectorStore(results=[]), StubLLM())

    resp = client.post("/chat", json={"message": "Can you help with AI agents?"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "NO_CONTEXT"
    assert body["grounded"] is False
    assert "[**Generative AI Development Services**](https://dataforest.ai/services/generative-ai)" in body["answer"]
    assert len(body["recommendations"]) == 1
    assert body["recommendations"][0]["title"] == "AI Agent Automation Case Study"
    assert body["lead_magnet_offer"] is not None
    assert body["lead_magnet_offer"]["title"] == "DATAFOREST Need-to-Solution Phrasebook"


def test_post_chat_returns_technical_error_status_on_failure() -> None:
    client = _make_client(
        StubVectorStore(error=RuntimeError("Qdrant down")),
        StubLLM(),
    )

    resp = client.post("/chat", json={"message": "What do you do?"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "TECHNICAL_ERROR"
    assert body["grounded"] is False
    assert body["error_type"] == "RuntimeError"


def test_post_chat_validates_empty_message() -> None:
    client = _make_client(StubVectorStore(), StubLLM())

    resp = client.post("/chat", json={"message": ""})

    assert resp.status_code == 422
