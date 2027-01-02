"""Stage 8: Lead Magnet consent & email delivery orchestrator.

Enforces all business rules from PROJECT_CONTEXT.md:
1. Ask for / accept email only after explicit user consent.
2. Validate email format before delivery (stay in `CAPTURING_EMAIL` on invalid email).
3. Save contact in `contacts` table (`LEAD_CAPTURED`) separately from analytics.
4. Track `LEAD_CAPTURED` separately from `RESOURCE_DELIVERY_SUCCEEDED` / `FAILED`.
5. Complete accepted deliveries regardless of whether the widget is subsequently closed.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from dataclasses import dataclass  # Зручний контейнер для результату доставки
from datetime import datetime  # Часові мітки в UTC
from pathlib import Path  # Читання файлу Lead Magnet з диска
from typing import Callable  # Ін'єкція годинника для тестів

from app.analytics.events import AnalyticsEventType  # Типи подій воронки лідів (Stage 9)
from app.analytics.repository import AnalyticsRepository, TraceRepository  # Збереження подій та трас
from app.analytics.service import AnalyticsService  # Сервіс аналітики й трасування
from app.analytics.tracer import TraceBuilder  # Вимірювання тривалості операції
from app.config import Settings, get_settings  # Налаштування пошти та шляху до файлу
from app.leads.email_sender import (  # Валідатор email та поштові провайдери
    EmailPayload,
    EmailSender,
    create_email_sender,
    validate_email_address,
)
from app.leads.repository import ContactRepository, DeliveryStatus  # Окрема таблиця контактів
from app.rag.catalog import DEFAULT_LEAD_MAGNET  # Назва та опис затвердженого Lead Magnet
from app.sessions.repository import (  # Робота із сесіями та повідомленнями в SQLite
    MessageRepository,
    SessionRecord,
    SessionRepository,
    SQLiteDatabase,
    utc_now,
)
from app.sessions.state_machine import SessionState, validate_transition  # Перевірка переходів


class SessionNotFoundError(LookupError):
    """Сесію з переданим `session_id` не знайдено в базі."""


@dataclass(frozen=True)
class LeadDeliveryResult:
    """Результат спроби зберегти контакт і надіслати Lead Magnet на email."""

    session_id: str
    state: SessionState
    contact_id: str | None
    lead_captured: bool
    delivery_status: str  # "CONSENT_REQUIRED", "INVALID_EMAIL", "SUCCEEDED", "FAILED"
    message: str
    error: str | None = None


class LeadService:
    """Керує згодою користувача, валідацією email, збереженням ліда та відправкою гайду."""

    def __init__(
        self,
        session_repo: SessionRepository,
        contact_repo: ContactRepository,
        email_sender: EmailSender,
        *,
        message_repo: MessageRepository | None = None,
        analytics: AnalyticsService | None = None,
        settings: Settings | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.sessions = session_repo
        self.contacts = contact_repo
        self.email_sender = email_sender
        self.messages = message_repo
        self.analytics = analytics
        self.settings = settings or get_settings()
        self._clock = clock

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        email_sender: EmailSender | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> LeadService:
        """Збирає `LeadService` із налаштувань `.env` та локальної SQLite."""
        cfg = settings or get_settings()
        db = SQLiteDatabase(cfg.sqlite_db_path)
        analytics = AnalyticsService(
            AnalyticsRepository(db),
            TraceRepository(db),
            settings=cfg,
            clock=clock,
        )
        return cls(
            SessionRepository(db),
            ContactRepository(db),
            email_sender or create_email_sender(cfg),
            message_repo=MessageRepository(db),
            analytics=analytics,
            settings=cfg,
            clock=clock,
        )

    def _transition(
        self,
        session: SessionRecord,
        target: SessionState,
        *,
        now: datetime,
    ) -> None:
        if session.state == target:
            return
        validate_transition(session.state, target)
        session.previous_state = session.state
        session.state = target
        session.updated_at = now

    def _move_to_capturing_email(
        self, session: SessionRecord, *, now: datetime
    ) -> None:
        """Акуратно переводить сесію у `CAPTURING_EMAIL` з дотриманням графа переходів."""
        if session.state == SessionState.CAPTURING_EMAIL:
            return
        if session.state == SessionState.OFFERING_MAGNET:
            self._transition(session, SessionState.CAPTURING_EMAIL, now=now)
            return
        if session.state in (
            SessionState.WAITING_FOR_INPUT,
            SessionState.QUALIFYING,
            SessionState.ABANDONED,
            SessionState.ERROR,
        ):
            self._transition(session, SessionState.PROCESSING, now=now)
            self._transition(session, SessionState.CAPTURING_EMAIL, now=now)
            return
        if session.state == SessionState.INITIALIZED:
            self._transition(session, SessionState.PROCESSING, now=now)
            self._transition(session, SessionState.CAPTURING_EMAIL, now=now)
            return
        if session.state == SessionState.PROCESSING:
            self._transition(session, SessionState.CAPTURING_EMAIL, now=now)
            return
        # Якщо сесія була у RECOMMENDING або FALLBACK, спершу переходимо в OFFERING_MAGNET.
        if session.state in (SessionState.RECOMMENDING, SessionState.FALLBACK):
            self._transition(session, SessionState.OFFERING_MAGNET, now=now)
            self._transition(session, SessionState.CAPTURING_EMAIL, now=now)

    def _load_lead_magnet_content(self) -> tuple[str, bytes | str]:
        """Читає файл затвердженого Lead Magnet з диска (PDF як bytes або текст)."""
        path = Path(self.settings.lead_magnet_path)
        if not path.exists():
            path = DEFAULT_LEAD_MAGNET.file_path
        if path.exists():
            if path.suffix.lower() == ".pdf":
                return path.name, path.read_bytes()
            return path.name, path.read_text(encoding="utf-8")
        return (
            "pain_to_solution_guide.md",
            f"# {DEFAULT_LEAD_MAGNET.title}\n\n{DEFAULT_LEAD_MAGNET.description}\n",
        )

    def deliver_lead_magnet(
        self,
        *,
        session_id: str,
        email: str,
        consent: bool = True,
        consent_source: str = "widget_form",
    ) -> LeadDeliveryResult:
        """Перевіряє згоду й email, зберігає контакт та надсилає Lead Magnet."""
        session = self.sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError(f"Session '{session_id}' not found.")

        now = self._clock()
        trace = TraceBuilder(
            "lead_delivery",
            session_id=session.session_id,
            visitor_id=session.visitor_id,
            created_at=now,
        )

        # 1. Без явної згоди email не приймаємо й не зберігаємо.
        if not consent:
            if self.analytics is not None:
                self.analytics.track_event(
                    AnalyticsEventType.EMAIL_SUBMITTED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"consent": False, "consent_source": consent_source, "valid_format": False},
                    created_at=now,
                )
                trace.metadata = {"delivery_status": "CONSENT_REQUIRED"}
                self.analytics.record_trace(trace.build())
            return LeadDeliveryResult(
                session_id=session.session_id,
                state=session.state,
                contact_id=None,
                lead_captured=False,
                delivery_status="CONSENT_REQUIRED",
                message="Please confirm that you would like us to email you the guide before submitting your address.",
            )

        # 2. Валідуємо формат email; при помилці залишаємо сесію в CAPTURING_EMAIL.
        is_valid, normalized_email = validate_email_address(email)
        if self.analytics is not None:
            # Важливо: саму адресу email в аналітику не пишемо (PII зберігається лише в contacts).
            self.analytics.track_event(
                AnalyticsEventType.EMAIL_SUBMITTED,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                trace_id=trace.trace_id,
                properties={
                    "consent": True,
                    "consent_source": consent_source,
                    "valid_format": bool(is_valid and normalized_email),
                },
                created_at=now,
            )

        if not is_valid or normalized_email is None:
            if session.state != SessionState.COMPLETED:
                self._move_to_capturing_email(session, now=now)
                session.last_activity_at = now
                self.sessions.save(session)
            if self.analytics is not None:
                trace.metadata = {"delivery_status": "INVALID_EMAIL"}
                self.analytics.record_trace(trace.build())
            return LeadDeliveryResult(
                session_id=session.session_id,
                state=session.state,
                contact_id=None,
                lead_captured=False,
                delivery_status="INVALID_EMAIL",
                message="That doesn't look like a valid email address. Please enter a valid email (for example, name@company.com).",
            )

        # 3. Захист від повторної відправки того самого матеріалу в межах однієї сесії.
        already_sent = self.contacts.find_delivered_for_session(
            session.session_id, normalized_email
        )
        if already_sent is not None:
            return LeadDeliveryResult(
                session_id=session.session_id,
                state=session.state,
                contact_id=already_sent.contact_id,
                lead_captured=True,
                delivery_status=DeliveryStatus.SUCCEEDED.value,
                message=f"We already sent '{DEFAULT_LEAD_MAGNET.title}' to {normalized_email} in this session.",
            )

        # 4. Переводимо сесію у CAPTURING_EMAIL (якщо ще не там) і зберігаємо контакт (LEAD_CAPTURED).
        if session.state != SessionState.COMPLETED:
            self._move_to_capturing_email(session, now=now)
            session.lead_magnet_offered = True
            session.last_activity_at = now
            self.sessions.save(session)

        contact = self.contacts.create(
            session_id=session.session_id,
            visitor_id=session.visitor_id,
            email=normalized_email,
            consent_given=True,
            consent_source=consent_source,
            lead_magnet_title=DEFAULT_LEAD_MAGNET.title,
            provider=self.email_sender.provider_name,
            now=now,
        )
        if self.analytics is not None:
            self.analytics.track_event(
                AnalyticsEventType.LEAD_CAPTURED,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                trace_id=trace.trace_id,
                properties={
                    "contact_id": contact.contact_id,
                    "provider": self.email_sender.provider_name,
                    "lead_magnet_title": DEFAULT_LEAD_MAGNET.title,
                },
                created_at=now,
            )

        # 5. Переходимо у DELIVERING_RESOURCE та виконуємо реальну/mock відправку.
        if session.state != SessionState.COMPLETED:
            self._transition(session, SessionState.DELIVERING_RESOURCE, now=now)
            self.sessions.save(session)

        attachment_name, attachment_content = self._load_lead_magnet_content()
        body_html = f"""\
<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:0;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="560" cellspacing="0" cellpadding="0" style="max-width:560px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;">
          <tr>
            <td style="background:#0e0a2e;padding:22px 24px;color:#ffffff;">
              <div style="font-size:11px;letter-spacing:0.08em;text-transform:uppercase;color:#93c5fd;font-weight:700;margin-bottom:4px;">DATAFOREST Client Guide</div>
              <div style="font-size:20px;font-weight:700;line-height:1.25;">{DEFAULT_LEAD_MAGNET.title}</div>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;font-size:15px;line-height:1.6;">
              <p style="margin:0 0 14px 0;">Hi there,</p>
              <p style="margin:0 0 14px 0;">Thanks for chatting with the <strong>DATAFOREST</strong> assistant! Attached is your PDF copy of <strong>{DEFAULT_LEAD_MAGNET.title}</strong>.</p>
              <p style="margin:0 0 20px 0;color:#475569;font-size:14px;">{DEFAULT_LEAD_MAGNET.description}</p>
              <p style="margin:0 0 22px 0;">
                <a href="https://dataforest.ai/contact-us" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:11px 18px;border-radius:8px;">Discuss Your Project With DATAFOREST</a>
              </p>
              <p style="margin:0;color:#64748b;font-size:13px;">Best regards,<br/><strong>DATAFOREST Team</strong> · <a href="https://dataforest.ai" style="color:#2563eb;text-decoration:none;">dataforest.ai</a></p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
        payload = EmailPayload(
            to_email=normalized_email,
            subject=f"Your copy: {DEFAULT_LEAD_MAGNET.title}",
            body_text=(
                "Hi there,\n\n"
                f"Thanks for chatting with the DATAFOREST assistant. Attached is your copy of "
                f"'{DEFAULT_LEAD_MAGNET.title}'.\n\n"
                "If you'd like to discuss any of these solutions in more detail, feel free to "
                "visit https://dataforest.ai.\n\n"
                "Best regards,\nDATAFOREST Team"
            ),
            body_html=body_html,
            attachment_name=attachment_name,
            attachment_content=attachment_content,
        )
        send_result = self.email_sender.send(payload)

        # 6. Фіксуємо результат доставки окремо від факту збереження контакту.
        if send_result.success:
            self.contacts.mark_delivery_succeeded(contact.contact_id, now=now)
            status_str = DeliveryStatus.SUCCEEDED.value
            reply_text = (
                f"Sent! I've emailed '{DEFAULT_LEAD_MAGNET.title}' to {normalized_email}. "
                "Let me know if you have any other questions about DATAFOREST."
            )
            event_name = "RESOURCE_DELIVERY_SUCCEEDED"
            if self.analytics is not None:
                self.analytics.track_event(
                    AnalyticsEventType.RESOURCE_DELIVERY_SUCCEEDED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={
                        "contact_id": contact.contact_id,
                        "provider": send_result.provider,
                    },
                    created_at=now,
                )
        else:
            self.contacts.mark_delivery_failed(
                contact.contact_id, send_result.error or "Email delivery failed"
            )
            status_str = DeliveryStatus.FAILED.value
            reply_text = (
                "I saved your request, but our email service couldn't deliver the guide right now. "
                "Please try again in a moment or check your email address."
            )
            event_name = "RESOURCE_DELIVERY_FAILED"
            trace.error_type = "EmailDeliveryError"
            if self.analytics is not None:
                self.analytics.track_event(
                    AnalyticsEventType.RESOURCE_DELIVERY_FAILED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={
                        "contact_id": contact.contact_id,
                        "provider": send_result.provider,
                        "error": send_result.error,
                    },
                    created_at=now,
                )

        if self.analytics is not None:
            trace.metadata = {
                "delivery_status": status_str,
                "provider": send_result.provider,
                "contact_id": contact.contact_id,
            }
            self.analytics.record_trace(trace.build())

        if session.state != SessionState.COMPLETED:
            self._transition(session, SessionState.WAITING_FOR_INPUT, now=now)
            session.last_activity_at = now
            self.sessions.save(session)

        if self.messages is not None:
            self.messages.add(
                session_id=session.session_id,
                role="assistant",
                verbatim_text=reply_text,
                state_at_time=session.state,
                grounded=True,
                analytical_metadata={
                    "event": event_name,
                    "contact_id": contact.contact_id,
                    "provider": send_result.provider,
                    "error": send_result.error,
                },
                now=now,
            )

        return LeadDeliveryResult(
            session_id=session.session_id,
            state=session.state,
            contact_id=contact.contact_id,
            lead_captured=True,
            delivery_status=status_str,
            message=reply_text,
            error=send_result.error,
        )
