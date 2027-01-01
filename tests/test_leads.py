"""Stage 8 tests: Lead Magnet consent, email validation, contact storage, and delivery."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.routes import (
    get_catalog_dep,
    get_lead_service_dep,
    get_llm_dep,
    get_session_service_dep,
    get_vector_store_dep,
)
from app.leads.email_sender import MockEmailSender, validate_email_address
from app.leads.repository import ContactRepository, DeliveryStatus
from app.leads.service import LeadService
from app.main import app
from app.rag.catalog import CatalogEntry, FallbackCatalog
from app.sessions.repository import MessageRepository, SessionRepository, SQLiteDatabase
from app.sessions.service import SessionService
from app.sessions.state_machine import SessionState


class _EmptyVectorStore:
    def similarity_search_with_score(self, query: str, k: int = 5, **kwargs):
        return []


def _build_services(tmp_path: Path, *, should_fail_email: bool = False):
    db = SQLiteDatabase(tmp_path / "stage8.db")
    session_repo = SessionRepository(db)
    message_repo = MessageRepository(db)
    contact_repo = ContactRepository(db)
    sender = MockEmailSender(should_fail=should_fail_email)
    clock = lambda: datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    lead_service = LeadService(
        session_repo,
        contact_repo,
        sender,
        message_repo=message_repo,
        clock=clock,
    )
    session_service = SessionService(
        session_repo,
        message_repo,
        lead_service=lead_service,
        clock=clock,
    )
    return session_service, lead_service, contact_repo, sender


def test_validate_email_address():
    assert validate_email_address("  Alex.G@Dataforest.AI ")[0] is True
    assert validate_email_address("  Alex.G@Dataforest.AI ")[1] == "alex.g@dataforest.ai"
    assert validate_email_address("not-an-email")[0] is False
    assert validate_email_address("user@localhost")[0] is False
    assert validate_email_address("user..name@example.com")[0] is False
    assert validate_email_address("")[0] is False


def test_consent_required_before_saving_contact_or_sending(tmp_path: Path):
    session_service, lead_service, contact_repo, sender = _build_services(tmp_path)
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="alex@example.com",
        consent=False,
    )

    assert result.delivery_status == "CONSENT_REQUIRED"
    assert result.lead_captured is False
    assert result.contact_id is None
    assert contact_repo.list_by_session(session.session_id) == []
    assert sender.sent_emails == []


def test_invalid_email_keeps_session_in_capturing_email(tmp_path: Path):
    session_service, lead_service, contact_repo, sender = _build_services(tmp_path)
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="invalid-email",
        consent=True,
    )

    assert result.delivery_status == "INVALID_EMAIL"
    assert result.state == SessionState.CAPTURING_EMAIL
    assert result.lead_captured is False
    assert contact_repo.list_by_session(session.session_id) == []
    assert sender.sent_emails == []


def test_valid_email_captures_contact_and_delivers_guide(tmp_path: Path):
    session_service, lead_service, contact_repo, sender = _build_services(tmp_path)
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="Client@Company.com",
        consent=True,
    )

    assert result.delivery_status == "SUCCEEDED"
    assert result.lead_captured is True
    assert result.contact_id is not None
    assert result.state == SessionState.WAITING_FOR_INPUT
    assert len(sender.sent_emails) == 1
    assert sender.sent_emails[0].to_email == "client@company.com"
    assert sender.sent_emails[0].attachment_name == "pain_to_solution_guide.pdf"
    assert sender.sent_emails[0].attachment_bytes().startswith(b"%PDF")
    assert sender.sent_emails[0].body_html is not None
    assert "DATAFOREST Need-to-Solution Phrasebook" in sender.sent_emails[0].body_html

    contacts = contact_repo.list_by_session(session.session_id)
    assert len(contacts) == 1
    assert contacts[0].delivery_status == DeliveryStatus.SUCCEEDED
    assert contacts[0].delivered_at is not None


def test_delivery_failure_records_lead_captured_separately_from_failed_delivery(tmp_path: Path):
    session_service, lead_service, contact_repo, _ = _build_services(
        tmp_path, should_fail_email=True
    )
    session = session_service.sessions.create()

    result = lead_service.deliver_lead_magnet(
        session_id=session.session_id,
        email="client@company.com",
        consent=True,
    )

    assert result.lead_captured is True
    assert result.delivery_status == "FAILED"
    assert result.error is not None
    contacts = contact_repo.list_by_session(session.session_id)
    assert len(contacts) == 1
    assert contacts[0].delivery_status == DeliveryStatus.FAILED
    assert contacts[0].delivered_at is None
    assert contacts[0].delivery_error is not None


def test_conversational_consent_and_email_capture_via_chat(tmp_path: Path):
    session_service, _, contact_repo, sender = _build_services(tmp_path)
    catalog = FallbackCatalog(
        entries=[
            CatalogEntry(
                source_id="svc-ai",
                title="AI Agents & Automation",
                content_type="service_page",
                service_category="generative_ai",
                url="https://dataforest.ai/services/ai",
                tags=("ai", "automation", "pricing"),
            )
        ]
    )

    # 1. Запит без прямого контексту в Qdrant, але з релевантною темою -> бот пропонує Lead Magnet (OFFERING_MAGNET)
    turn1 = session_service.handle_chat_turn(
        "How much does AI automation cost?",
        vector_store=_EmptyVectorStore(),
        catalog=catalog,
    )
    assert turn1.session.state == SessionState.OFFERING_MAGNET
    assert turn1.outcome.lead_magnet_offered is True

    # 2. Користувач дає явну згоду -> переходимо в CAPTURING_EMAIL
    turn2 = session_service.handle_chat_turn(
        "Yes, please send it",
        session_id=turn1.session.session_id,
        vector_store=_EmptyVectorStore(),
        catalog=catalog,
    )
    assert turn2.session.state == SessionState.CAPTURING_EMAIL
    assert len(sender.sent_emails) == 0

    # 3. Невалідний email -> залишаємось у CAPTURING_EMAIL
    turn3 = session_service.handle_chat_turn(
        "bad-email-format",
        session_id=turn1.session.session_id,
        vector_store=_EmptyVectorStore(),
        catalog=catalog,
    )
    assert turn3.session.state == SessionState.CAPTURING_EMAIL
    assert len(sender.sent_emails) == 0

    # 4. Валідний email -> контакт збережено, лист надіслано
    turn4 = session_service.handle_chat_turn(
        "alex@company.com",
        session_id=turn1.session.session_id,
        vector_store=_EmptyVectorStore(),
        catalog=catalog,
    )
    assert turn4.session.state == SessionState.WAITING_FOR_INPUT
    assert len(sender.sent_emails) == 1
    assert len(contact_repo.list_by_session(turn1.session.session_id)) == 1


def test_api_deliver_lead_magnet_and_widget_close_preserves_contact(tmp_path: Path):
    session_service, lead_service, contact_repo, sender = _build_services(tmp_path)
    app.dependency_overrides[get_session_service_dep] = lambda: session_service
    app.dependency_overrides[get_lead_service_dep] = lambda: lead_service
    app.dependency_overrides[get_vector_store_dep] = lambda: _EmptyVectorStore()
    app.dependency_overrides[get_catalog_dep] = lambda: FallbackCatalog(entries=[])
    app.dependency_overrides[get_llm_dep] = lambda: None

    try:
        client = TestClient(app)
        chat_resp = client.post("/chat", json={"message": "Random unknown topic"})
        assert chat_resp.status_code == 200
        session_id = chat_resp.json()["session_id"]

        deliver_resp = client.post(
            "/leads/deliver",
            json={"session_id": session_id, "email": "lead@company.com", "consent": True},
        )
        assert deliver_resp.status_code == 200
        body = deliver_resp.json()
        assert body["lead_captured"] is True
        assert body["delivery_status"] == "SUCCEEDED"
        assert len(sender.sent_emails) == 1

        # Закриття віджета (USER_CLOSED) після доставки не скасовує й не видаляє лід.
        close_resp = client.post(f"/sessions/{session_id}/close", json={"reason": "USER_CLOSED"})
        assert close_resp.status_code == 200
        assert close_resp.json()["state"] == "COMPLETED"
        assert len(contact_repo.list_by_session(session_id)) == 1
    finally:
        app.dependency_overrides.clear()


def test_lead_magnet_is_not_offered_again_after_delivery(tmp_path: Path) -> None:
    session_service, lead_service, _, sender = _build_services(tmp_path)
    catalog = FallbackCatalog(
        entries=[
            CatalogEntry(
                source_id="svc-ai",
                title="AI Agents & Automation",
                content_type="service_page",
                service_category="generative_ai",
                url="https://dataforest.ai/services/ai",
                tags=("ai", "automation", "pricing"),
            )
        ]
    )
    app.dependency_overrides[get_session_service_dep] = lambda: session_service
    app.dependency_overrides[get_lead_service_dep] = lambda: lead_service
    app.dependency_overrides[get_vector_store_dep] = lambda: _EmptyVectorStore()
    app.dependency_overrides[get_catalog_dep] = lambda: catalog
    app.dependency_overrides[get_llm_dep] = lambda: None

    try:
        client = TestClient(app)

        first = client.post("/chat", json={"message": "How much does AI automation cost?", "visitor_id": "vis-repeat"})
        assert first.status_code == 200
        assert first.json()["lead_magnet_offer"] is not None
        session_id = first.json()["session_id"]

        deliver = client.post(
            "/leads/deliver",
            json={"session_id": session_id, "email": "lead@company.com", "consent": True},
        )
        assert deliver.status_code == 200
        assert len(sender.sent_emails) == 1

        # Повторне fallback-питання у тій же сесії або від того ж visitor_id не пропонує магніт знову.
        follow_up = client.post(
            "/chat",
            json={"message": "How much does AI automation take?", "session_id": session_id, "visitor_id": "vis-repeat"},
        )
        assert follow_up.status_code == 200
        assert follow_up.json()["lead_magnet_offer"] is None
        assert "Need-to-Solution Phrasebook" not in follow_up.json()["answer"]

        new_session = client.post(
            "/chat",
            json={"message": "AI automation pricing details", "visitor_id": "vis-repeat"},
        )
        assert new_session.status_code == 200
        assert new_session.json()["lead_magnet_offer"] is None
    finally:
        app.dependency_overrides.clear()
