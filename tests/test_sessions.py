"""Stage 6 tests: 14-state machine, SQLite repositories, timeouts, recovery, and API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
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
from app.sessions.state_machine import (
    InvalidStateTransitionError,
    SessionState,
    can_transition,
    validate_transition,
)


class FakeClock:
    """Керований годинник для миттєвої перевірки 10-хв і 30-хв тайм-аутів у тестах."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, *, minutes: int = 0, seconds: int = 0) -> datetime:
        self.now += timedelta(minutes=minutes, seconds=seconds)
        return self.now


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
    def __init__(self, content: str = "Grounded answer.") -> None:
        self.content = content

    def invoke(self, messages):
        return SimpleNamespace(content=self.content)


def _sufficient_doc() -> Document:
    return Document(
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
            )
        ]
    )


def _make_service(tmp_path, clock: FakeClock) -> SessionService:
    db_path = tmp_path / "test_sessions.db"
    settings = Settings(
        sqlite_db_path=str(db_path),
        session_inactivity_timeout_minutes=10,
        session_recovery_window_minutes=30,
        max_qualification_turns=3,
    )
    db = SQLiteDatabase(db_path)
    return SessionService(
        SessionRepository(db),
        MessageRepository(db),
        settings=settings,
        clock=clock,
    )


def test_state_machine_has_all_14_states_and_validates_transitions() -> None:
    assert len(SessionState) == 14
    assert can_transition(SessionState.INITIALIZED, SessionState.PROCESSING) is True
    assert can_transition(SessionState.COMPLETED, SessionState.PROCESSING) is False

    with pytest.raises(InvalidStateTransitionError):
        validate_transition(SessionState.INITIALIZED, SessionState.DELIVERING_RESOURCE)


def test_session_persists_verbatim_messages_separately_from_analytics(tmp_path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock)
    store = StubVectorStore(results=[(_sufficient_doc(), 0.88)])
    llm = StubLLM(content="DATAFOREST builds custom AI agents.")

    raw_question = "  We have manual spreadsheets and need AI agents?  "
    turn = service.handle_chat_turn(
        raw_question,
        visitor_id="visitor-123",
        vector_store=store,
        llm=llm,
        catalog=_stub_catalog(),
    )

    assert turn.session.state == SessionState.WAITING_FOR_INPUT
    assert turn.transitions == [
        "INITIALIZED",
        "PROCESSING",
        "RETRIEVING_CONTEXT",
        "RESPONDING",
        "WAITING_FOR_INPUT",
    ]
    assert "generative_ai" in turn.session.detected_needs
    assert "manual_work" in turn.session.pain_points

    loaded = service.get_session_with_messages(turn.session.session_id)
    assert loaded is not None
    session, history = loaded
    assert session.visitor_id == "visitor-123"
    assert len(history) == 2
    assert history[0].role == "user"
    assert history[0].verbatim_text == raw_question
    assert history[0].analytical_metadata["intent"] == "question"
    assert history[1].role == "assistant"
    assert history[1].grounded is True


def test_inactivity_timeout_transitions_to_abandoned_and_recovers_within_30_min(tmp_path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock)
    store = StubVectorStore(results=[(_sufficient_doc(), 0.88)])
    llm = StubLLM()

    first = service.handle_chat_turn(
        "Do you build AI agents?",
        vector_store=store,
        llm=llm,
        catalog=_stub_catalog(),
    )
    sid = first.session.session_id

    # Через 11 хвилин бездіяльності сесія має перейти в ABANDONED.
    clock.advance(minutes=11)
    check = service.get_session_with_messages(sid)
    assert check is not None
    assert check[0].state == SessionState.ABANDONED
    assert check[0].closed_reason == "USER_INACTIVE"

    # Повернення через 20 хв після переходу в ABANDONED (загалом 31 хв від першого повідомлення,
    # але лише 21 хв від моменту ABANDONED) -> має відновити ту саму сесію!
    clock.advance(minutes=20)
    resumed_turn = service.handle_chat_turn(
        "Also, what about RAG pipelines?",
        session_id=sid,
        vector_store=store,
        llm=llm,
        catalog=_stub_catalog(),
    )
    assert resumed_turn.session.session_id == sid
    assert resumed_turn.resumed is True
    assert resumed_turn.topic_changed is True
    assert resumed_turn.session.state == SessionState.WAITING_FOR_INPUT


def test_returning_after_30_min_recovery_window_starts_new_session(tmp_path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock)
    store = StubVectorStore(results=[(_sufficient_doc(), 0.88)])
    llm = StubLLM()

    first = service.handle_chat_turn(
        "Do you build AI agents?",
        vector_store=store,
        llm=llm,
        catalog=_stub_catalog(),
    )
    old_sid = first.session.session_id

    # 10 хв очікування (ABANDONED) + 31 хв після ABANDONED = 41 хв -> вікно відновлення минуло.
    clock.advance(minutes=41)
    second = service.handle_chat_turn(
        "Hello again",
        session_id=old_sid,
        vector_store=store,
        llm=llm,
        catalog=_stub_catalog(),
    )
    assert second.session.session_id != old_sid
    assert second.resumed is False


def test_api_session_lifecycle_and_user_closed_endpoint(tmp_path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock)
    app = create_app()
    app.dependency_overrides[get_vector_store_dep] = lambda: StubVectorStore(
        results=[(_sufficient_doc(), 0.88)]
    )
    app.dependency_overrides[get_catalog_dep] = _stub_catalog
    app.dependency_overrides[get_llm_dep] = lambda: StubLLM()
    app.dependency_overrides[get_session_service_dep] = lambda: service

    client = TestClient(app)
    chat_resp = client.post("/chat", json={"message": "Do you build AI agents?"})
    assert chat_resp.status_code == 200
    body = chat_resp.json()
    sid = body["session_id"]
    assert body["state"] == "WAITING_FOR_INPUT"
    assert body["resumed"] is False

    get_resp = client.get(f"/sessions/{sid}")
    assert get_resp.status_code == 200
    assert len(get_resp.json()["messages"]) == 2

    close_resp = client.post(f"/sessions/{sid}/close", json={"reason": "USER_CLOSED"})
    assert close_resp.status_code == 200
    assert close_resp.json()["state"] == "COMPLETED"
    assert close_resp.json()["closed_reason"] == "USER_CLOSED"
