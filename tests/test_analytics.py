"""Stage 9 tests: Analytics events, PII isolation, execution traces, Langfuse hook, and API."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.analytics.events import AnalyticsEventType, sanitize_properties
from app.analytics.repository import AnalyticsRepository, TraceRepository
from app.analytics.service import AnalyticsService
from app.analytics.tracer import LangfuseHook
from app.api.routes import (
    get_analytics_service_dep,
    get_catalog_dep,
    get_lead_service_dep,
    get_llm_dep,
    get_session_service_dep,
    get_vector_store_dep,
)
from app.config import Settings
from app.leads.email_sender import EmailPayload, EmailSendResult, EmailSender
from app.leads.repository import ContactRepository
from app.leads.service import LeadService
from app.main import app
from app.rag.catalog import CatalogEntry, FallbackCatalog, LeadMagnetInfo
from app.sessions.repository import (
    MessageRepository,
    SQLiteDatabase,
    SessionRepository,
)
from app.sessions.service import SessionService


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


class FakeVectorStore:
    def __init__(self, docs_with_scores=None, error: Exception | None = None) -> None:
        self._docs = docs_with_scores or []
        self._error = error

    def similarity_search_with_score(
        self, query: str, k: int = 5, filter=None, **kwargs
    ):
        if self._error is not None:
            raise self._error
        return self._docs[:k]


class FakeLLMResponse:
    def __init__(self, content: str) -> None:
        self.content = content


class FakeLLM:
    def __init__(self, reply: str = "DATAFOREST provides Data Engineering and GenAI.") -> None:
        self.reply = reply

    def invoke(self, messages):
        return FakeLLMResponse(self.reply)


class FailingSender(EmailSender):
    provider_name = "failing_mock"

    def send(self, payload: EmailPayload) -> EmailSendResult:
        return EmailSendResult(
            success=False,
            provider=self.provider_name,
            error="Simulated SMTP timeout",
        )


def _make_catalog() -> FallbackCatalog:
    entries = [
        CatalogEntry(
            source_id="svc_ai",
            title="AI Agents & RAG",
            content_type="service_page",
            url="https://dataforest.ai/services/ai-agents",
            service_category="generative_ai",
            description="Production RAG assistants.",
        ),
        CatalogEntry(
            source_id="case_1",
            title="Logistics Automation Case",
            content_type="case_study",
            url="https://dataforest.ai/cases/logistics",
            service_category="data_engineering",
            description="Automated pipelines for logistics.",
        ),
    ]
    return FallbackCatalog(
        entries=entries,
        lead_magnet=LeadMagnetInfo(
            title="Data & AI Pain-to-Solution Guide",
            description="Practical guide.",
            file_path=Path("resources/lead_magnets/pain_to_solution_guide.md"),
        ),
    )


def _build_services(tmp_path: Path):
    clock = FakeClock(datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc))
    settings = Settings(
        sqlite_db_path=str(tmp_path / "stage9.db"),
        similarity_threshold=0.74,
        off_topic_threshold=0.55,
        session_inactivity_timeout_minutes=10,
        session_recovery_window_minutes=30,
        max_qualification_turns=3,
    )
    db = SQLiteDatabase(settings.sqlite_db_path)
    analytics = AnalyticsService(
        AnalyticsRepository(db),
        TraceRepository(db),
        settings=settings,
        clock=clock,
    )
    session_repo = SessionRepository(db)
    message_repo = MessageRepository(db)
    contact_repo = ContactRepository(db)
    from app.leads.email_sender import MockEmailSender

    lead_service = LeadService(
        session_repo,
        contact_repo,
        MockEmailSender(),
        message_repo=message_repo,
        analytics=analytics,
        settings=settings,
        clock=clock,
    )
    session_service = SessionService(
        session_repo,
        message_repo,
        lead_service=lead_service,
        analytics=analytics,
        settings=settings,
        clock=clock,
    )
    return session_service, lead_service, analytics, clock


def test_sanitize_properties_strips_pii():
    cleaned = sanitize_properties(
        {
            "email": "secret@company.com",
            "user_email": "secret@company.com",
            "nested": {"api_key": "123", "ok": "value"},
            "provider": "mock",
        }
    )
    assert "email" not in cleaned
    assert "user_email" not in cleaned
    assert cleaned["provider"] == "mock"
    assert cleaned["nested"] == {"ok": "value"}


def test_chat_turn_logs_events_and_trace_for_sufficient_and_followup(tmp_path: Path):
    session_service, _, analytics, _ = _build_services(tmp_path)
    doc = Document(
        page_content="DATAFOREST builds custom AI agents and data pipelines.",
        metadata={
            "source_id": "svc_ai",
            "document_title": "AI Agents & RAG",
            "content_type": "service_page",
            "url": "https://dataforest.ai/services/ai-agents",
        },
    )
    # 1. SUFFICIENT turn with need & pain signals
    turn1 = session_service.handle_chat_turn(
        "Our manual data pipeline is slow, how can AI agents help?",
        vector_store=FakeVectorStore([(doc, 0.88)]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    events1 = analytics.events.list_events(session_id=turn1.session.session_id)
    types1 = [e.event_type for e in events1]
    assert AnalyticsEventType.MESSAGE_SENT in types1
    assert AnalyticsEventType.NEED_DETECTED in types1
    assert AnalyticsEventType.PAIN_DETECTED in types1
    assert AnalyticsEventType.BOT_RESPONSE in types1

    traces1 = analytics.traces.list_traces(session_id=turn1.session.session_id)
    assert len(traces1) == 1
    assert traces1[0].retrieval_status == "SUFFICIENT"
    assert traces1[0].best_score == 0.88
    assert traces1[0].grounded is True
    assert any(s["name"] == "retrieval" for s in traces1[0].spans)
    assert any(s["name"] == "llm_generation" for s in traces1[0].spans)

    # 2. LOW_RELEVANCE turn -> triggers LOW_RELEVANCE and FOLLOWUP_ASKED (when magnet not offered or qualifying)
    turn2 = session_service.handle_chat_turn(
        "Do you build ERP modules?",
        session_id=turn1.session.session_id,
        vector_store=FakeVectorStore([(doc, 0.62)]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    events2 = analytics.events.list_events(session_id=turn1.session.session_id)
    types2 = [e.event_type for e in events2]
    assert AnalyticsEventType.LOW_RELEVANCE in types2
    assert AnalyticsEventType.SERVICE_RECOMMENDED in types2
    assert AnalyticsEventType.TOPIC_CHANGED in types2
    assert turn2.session.session_id == turn1.session.session_id


def test_off_topic_no_context_and_technical_error_are_separated(tmp_path: Path):
    session_service, _, analytics, _ = _build_services(tmp_path)
    doc = Document(
        page_content="DATAFOREST overview.",
        metadata={"source_id": "svc_ai", "document_title": "AI", "content_type": "service_page"},
    )

    # OFF_TOPIC
    t_off = session_service.handle_chat_turn(
        "What is the best pizza recipe?",
        vector_store=FakeVectorStore([(doc, 0.31)]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    # NO_CONTEXT
    t_none = session_service.handle_chat_turn(
        "Tell me about quantum flux",
        vector_store=FakeVectorStore([]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    # TECHNICAL_ERROR
    t_err = session_service.handle_chat_turn(
        "What services do you offer?",
        vector_store=FakeVectorStore(error=RuntimeError("Qdrant offline")),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )

    assert any(
        e.event_type == AnalyticsEventType.OFF_TOPIC
        for e in analytics.events.list_events(session_id=t_off.session.session_id)
    )
    assert any(
        e.event_type == AnalyticsEventType.NO_CONTEXT
        for e in analytics.events.list_events(session_id=t_none.session.session_id)
    )
    err_events = analytics.events.list_events(session_id=t_err.session.session_id)
    assert any(e.event_type == AnalyticsEventType.TECHNICAL_ERROR for e in err_events)
    assert not any(e.event_type == AnalyticsEventType.NO_CONTEXT for e in err_events)

    err_traces = analytics.traces.list_traces(session_id=t_err.session.session_id)
    assert err_traces[0].retrieval_status == "TECHNICAL_ERROR"
    assert err_traces[0].error_type == "RuntimeError"


def test_session_timeout_resume_and_close_events(tmp_path: Path):
    session_service, _, analytics, clock = _build_services(tmp_path)
    doc = Document(
        page_content="DATAFOREST builds AI systems.",
        metadata={"source_id": "svc_ai", "document_title": "AI", "content_type": "service_page"},
    )
    t1 = session_service.handle_chat_turn(
        "What AI services do you offer?",
        vector_store=FakeVectorStore([(doc, 0.85)]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    sid = t1.session.session_id

    # Advance 12 min (> 10 min inactivity) and resume within 30 min window
    clock.advance(minutes=12)
    t2 = session_service.handle_chat_turn(
        "And how long does delivery take?",
        session_id=sid,
        vector_store=FakeVectorStore([(doc, 0.85)]),
        llm=FakeLLM(),
        catalog=_make_catalog(),
    )
    assert t2.resumed is True

    session_service.close_session(sid, reason="USER_CLOSED")

    events = analytics.events.list_events(session_id=sid)
    ended = [e for e in events if e.event_type == AnalyticsEventType.SESSION_ENDED]
    assert [e.properties.get("reason") for e in ended] == ["USER_INACTIVE", "USER_CLOSED"]
    assert any(e.event_type == AnalyticsEventType.SESSION_RESUMED for e in events)


def test_lead_funnel_events_exclude_email_pii(tmp_path: Path):
    session_service, lead_service, analytics, _ = _build_services(tmp_path)
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="client@example.com",
        consent=True,
    )
    assert result.delivery_status == "SUCCEEDED"

    events = analytics.events.list_events(session_id=session.session_id)
    types = [e.event_type for e in events]
    assert AnalyticsEventType.EMAIL_SUBMITTED in types
    assert AnalyticsEventType.LEAD_CAPTURED in types
    assert AnalyticsEventType.RESOURCE_DELIVERY_SUCCEEDED in types

    # Переконуємося, що email НЕ потрапив ні в події, ні в траси.
    serialized_events = json.dumps([e.properties for e in events])
    assert "client@example.com" not in serialized_events

    traces = analytics.traces.list_traces(session_id=session.session_id)
    assert len(traces) == 1
    assert traces[0].operation == "lead_delivery"
    assert "client@example.com" not in json.dumps(traces[0].metadata)


def test_lead_delivery_failure_logs_separate_event(tmp_path: Path):
    session_service, lead_service, analytics, _ = _build_services(tmp_path)
    lead_service.email_sender = FailingSender()
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="client@example.com",
        consent=True,
    )
    assert result.lead_captured is True
    assert result.delivery_status == "FAILED"

    types = [e.event_type for e in analytics.events.list_events(session_id=session.session_id)]
    assert AnalyticsEventType.LEAD_CAPTURED in types
    assert AnalyticsEventType.RESOURCE_DELIVERY_FAILED in types
    assert AnalyticsEventType.RESOURCE_DELIVERY_SUCCEEDED not in types


def test_langfuse_hook_disabled_and_mocked_enabled():
    disabled = LangfuseHook(Settings(langfuse_enabled=False))
    assert disabled.enabled is False

    class MockLangfuseClient:
        def __init__(self) -> None:
            self.traces = []
            self.events = []

        def trace(self, **kwargs):
            self.traces.append(kwargs)
            return self

        def span(self, **kwargs):
            return self

        def event(self, **kwargs):
            self.events.append(kwargs)

    mock_client = MockLangfuseClient()
    hook = LangfuseHook(
        Settings(
            langfuse_enabled=True,
            langfuse_public_key="pk-test",
            langfuse_secret_key="sk-test",
        ),
        client=mock_client,
    )
    assert hook.enabled is True


def test_analytics_api_endpoints(tmp_path: Path):
    session_service, lead_service, analytics, _ = _build_services(tmp_path)
    doc = Document(
        page_content="DATAFOREST builds production RAG systems.",
        metadata={"source_id": "svc_ai", "document_title": "AI", "content_type": "service_page"},
    )
    app.dependency_overrides[get_session_service_dep] = lambda: session_service
    app.dependency_overrides[get_lead_service_dep] = lambda: lead_service
    app.dependency_overrides[get_analytics_service_dep] = lambda: analytics
    app.dependency_overrides[get_vector_store_dep] = lambda: FakeVectorStore([(doc, 0.9)])
    app.dependency_overrides[get_llm_dep] = lambda: FakeLLM()
    app.dependency_overrides[get_catalog_dep] = _make_catalog

    try:
        client = TestClient(app)

        # Widget UI events
        open_resp = client.post(
            "/analytics/events",
            json={"event_type": "WIDGET_OPENED", "visitor_id": "v_1"},
        )
        assert open_resp.status_code == 200
        assert open_resp.json()["event_type"] == "WIDGET_OPENED"

        # Backend-only events cannot be spoofed from widget
        bad_resp = client.post(
            "/analytics/events",
            json={"event_type": "LEAD_CAPTURED", "visitor_id": "v_1"},
        )
        assert bad_resp.status_code == 400

        # Chat turn generates trace & events
        chat_resp = client.post("/chat", json={"message": "Do you build RAG?"})
        assert chat_resp.status_code == 200
        sid = chat_resp.json()["session_id"]

        events_resp = client.get(f"/analytics/events?session_id={sid}")
        assert events_resp.status_code == 200
        assert events_resp.json()["count"] >= 2

        traces_resp = client.get(f"/analytics/traces?session_id={sid}")
        assert traces_resp.status_code == 200
        assert traces_resp.json()["count"] == 1
        assert traces_resp.json()["traces"][0]["retrieval_status"] == "SUFFICIENT"

        summary_resp = client.get("/analytics/summary")
        assert summary_resp.status_code == 200
        summary = summary_resp.json()
        assert summary["total_events"] >= 3
        assert summary["traces"]["total_traces"] == 1
        assert summary["traces"]["retrieval_status_counts"]["SUFFICIENT"] == 1
    finally:
        app.dependency_overrides.clear()
