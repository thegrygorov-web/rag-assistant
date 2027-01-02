"""Stage 6: Session lifecycle service & 14-state machine orchestrator.

Manages anonymous visitor sessions, 10-minute inactivity timeouts, 30-minute
recovery windows, topic changes, qualification turn limits (max 3), and
separates verbatim user messages from analytical interpretation.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import re  # Прості регулярні вирази для розбору слів без важких зовнішніх бібліотек
from dataclasses import dataclass, field  # Структури для повернення результату ходу діалогу
from datetime import datetime, timedelta  # Точний підрахунок тайм-аутів (10 хв і 30 хв)
from typing import Any, Callable  # Підказки типів для ін'єкції годинника (зручно в тестах)

# Наші власні модулі проєкту:
from app.analytics.events import AnalyticsEventType  # Типи аналітичних подій (Stage 9)
from app.analytics.repository import AnalyticsRepository, TraceRepository  # Збереження подій і трас у SQLite
from app.analytics.service import AnalyticsService  # Сервіс аналітики та трасування (Stage 9)
from app.analytics.tracer import TraceBuilder  # Конструктор траси одного ходу діалогу
from app.config import Settings, get_settings  # Налаштування тайм-аутів і шляху до SQLite
from app.leads.email_sender import create_email_sender  # Відправник email (mock / smtp / resend)
from app.leads.repository import ContactRepository  # Окреме збереження контактів (Stage 8)
from app.leads.service import LeadService  # Оркестратор згоди та доставки Lead Magnet (Stage 8)
from app.rag.catalog import DEFAULT_LEAD_MAGNET, FallbackCatalog  # Перевірений каталог рекомендацій DATAFOREST
from app.rag.generator import GenerationOutcome, generate_rag_reply  # RAG-пайплайн (Stage 5)
from app.rag.retriever import RetrievalStatus  # Статуси пошуку (SUFFICIENT, LOW_RELEVANCE, NO_CONTEXT, TECHNICAL_ERROR)
from app.sessions.repository import (  # Робота з таблицями sessions і messages у SQLite
    MessageRecord,
    MessageRepository,
    SessionRecord,
    SessionRepository,
    SQLiteDatabase,
    utc_now,
)
from app.sessions.state_machine import (  # 14 станів і перевірка дозволених переходів
    WAITING_STATES,
    SessionState,
    validate_transition,
)

# Ключові слова для простого й прозорого визначення потреб та болючих точок (без зайвої магії).
_NEED_KEYWORDS: dict[str, tuple[str, ...]] = {
    "generative_ai": ("ai", "agent", "agents", "rag", "llm", "chatbot", "assistant", "genai"),
    "data_engineering": ("pipeline", "etl", "elt", "warehouse", "lakehouse", "data", "integration"),
    "analytics": ("analytics", "bi", "dashboard", "reporting", "insights", "forecast"),
    "web_scraping": ("scraping", "crawl", "crawler", "extract", "serp", "google search"),
    "devops": ("devops", "cloud", "kubernetes", "docker", "ci/cd", "infrastructure"),
}

_PAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "manual_work": ("manual", "manually", "spreadsheet", "copy-paste", "repetitive"),
    "slow_processes": ("slow", "bottleneck", "latency", "delay", "hours"),
    "data_silos": ("silo", "silos", "scattered", "fragmented", "disconnected"),
    "high_cost": ("cost", "expensive", "budget", "overhead"),
    "reliability": ("error", "errors", "broken", "fail", "failing", "inaccurate"),
}

_QUESTION_STARTERS = (
    "what",
    "how",
    "do you",
    "can you",
    "could you",
    "tell me",
    "why",
    "when",
    "where",
    "who",
    "which",
    "does ",
    "is ",
    "are ",
)


def _tokenize(text: str) -> set[str]:
    """Розбиває текст на прості слова в нижньому регістрі для порівняння тем."""
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def extract_analytical_signals(message: str) -> dict[str, Any]:
    """Виділяє намір, потреби та болючі точки окремо від дослівного тексту повідомлення."""
    lowered = message.strip().lower()
    tokens = _tokenize(lowered)

    needs = [
        need
        for need, keywords in _NEED_KEYWORDS.items()
        if any(kw in lowered or kw in tokens for kw in keywords)
    ]
    pains = [
        pain
        for pain, keywords in _PAIN_KEYWORDS.items()
        if any(kw in lowered or kw in tokens for kw in keywords)
    ]

    if "?" in lowered or lowered.startswith(_QUESTION_STARTERS):
        intent = "question"
    elif needs or pains:
        intent = "need_statement"
    else:
        intent = "clarification"

    return {
        "intent": intent,
        "needs": needs,
        "pain_points": pains,
    }


def detect_topic_change(
    last_topic: str | None,
    new_message: str,
    current_state: SessionState,
) -> bool:
    """Визначає, чи користувач змінив тему посеред діалогу/уточнення."""
    if not last_topic:
        return False

    lowered = new_message.strip().lower()
    is_standalone_question = "?" in lowered or lowered.startswith(_QUESTION_STARTERS)
    if not is_standalone_question and current_state != SessionState.QUALIFYING:
        return False

    prev_tokens = _tokenize(last_topic) - {"what", "how", "do", "you", "can", "the", "a", "an", "is", "are", "for", "with", "about", "dataforest"}
    new_tokens = _tokenize(lowered) - {"what", "how", "do", "you", "can", "the", "a", "an", "is", "are", "for", "with", "about", "dataforest"}

    if not prev_tokens or not new_tokens:
        return False

    overlap = len(prev_tokens & new_tokens) / max(len(new_tokens), 1)
    # Якщо це самостійне запитання і спільних змістових слів майже немає (< 20%), тема змінилася.
    return is_standalone_question and overlap < 0.2


_CONSENT_PHRASES = (
    "yes",
    "yeah",
    "yep",
    "sure",
    "ok",
    "okay",
    "please",
    "send it",
    "send me",
    "sounds good",
    "go ahead",
    "i'd like",
    "i would like",
)

_DECLINE_PHRASES = (
    "no",
    "no thanks",
    "no thank you",
    "not now",
    "nope",
    "skip",
    "cancel",
    "never mind",
    "nevermind",
    "decline",
)

_EMAIL_TOKEN_RE = re.compile(r"[^\s,;<>]+@[^\s,;<>]+")


def _is_consent_reply(text: str) -> bool:
    lowered = text.strip().lower()
    return any(
        lowered == phrase or lowered.startswith(phrase + " ") or lowered.startswith(phrase + ",")
        for phrase in _CONSENT_PHRASES
    )


def _is_decline_reply(text: str) -> bool:
    lowered = text.strip().lower()
    return any(
        lowered == phrase or lowered.startswith(phrase + " ") or lowered.startswith(phrase + ",")
        for phrase in _DECLINE_PHRASES
    )


def _extract_email_candidate(text: str) -> str | None:
    match = _EMAIL_TOKEN_RE.search(text.strip())
    return match.group(0) if match else None


@dataclass
class ChatTurnResult:
    """Повний результат одного ходу розмови разом зі станом сесії."""

    session: SessionRecord
    outcome: GenerationOutcome
    resumed: bool = False
    topic_changed: bool = False
    transitions: list[str] = field(default_factory=list)


class SessionService:
    """Керує життєвим циклом сесій, переходами станів та збереженням діалогу."""

    def __init__(
        self,
        session_repo: SessionRepository,
        message_repo: MessageRepository,
        *,
        lead_service: LeadService | None = None,
        analytics: AnalyticsService | None = None,
        settings: Settings | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.sessions = session_repo
        self.messages = message_repo
        self.settings = settings or get_settings()
        self._clock = clock
        self.lead_service = lead_service
        if analytics is not None:
            self.analytics: AnalyticsService | None = analytics
        elif hasattr(session_repo, "db"):
            db = session_repo.db
            self.analytics = AnalyticsService(
                AnalyticsRepository(db),
                TraceRepository(db),
                settings=self.settings,
                clock=clock,
            )
        else:
            self.analytics = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> SessionService:
        """Зручний конструктор для продакшену: підключає SQLite за шляхом із `.env`."""
        cfg = settings or get_settings()
        db = SQLiteDatabase(cfg.sqlite_db_path)
        session_repo = SessionRepository(db)
        message_repo = MessageRepository(db)
        analytics = AnalyticsService(
            AnalyticsRepository(db),
            TraceRepository(db),
            settings=cfg,
            clock=clock,
        )
        lead_service = LeadService(
            session_repo,
            ContactRepository(db),
            create_email_sender(cfg),
            message_repo=message_repo,
            analytics=analytics,
            settings=cfg,
            clock=clock,
        )
        return cls(
            session_repo,
            message_repo,
            lead_service=lead_service,
            analytics=analytics,
            settings=cfg,
            clock=clock,
        )

    def _transition(
        self,
        session: SessionRecord,
        target: SessionState,
        *,
        now: datetime | None = None,
        history: list[str] | None = None,
    ) -> SessionRecord:
        """Виконує перевірений перехід стану й оновлює часові мітки сесії."""
        if session.state == target:
            return session
        validate_transition(session.state, target)
        ts = now or self._clock()
        session.previous_state = session.state
        session.state = target
        session.updated_at = ts
        if history is not None:
            history.append(target.value)
        return session

    def apply_inactivity_timeout(
        self,
        session: SessionRecord,
        *,
        now: datetime | None = None,
    ) -> SessionRecord:
        """Переводить сесію в `ABANDONED`, якщо вона чекала на відповідь довше 10 хв."""
        ts = now or self._clock()
        if session.state not in WAITING_STATES:
            return session

        timeout = timedelta(minutes=self.settings.session_inactivity_timeout_minutes)
        elapsed = ts - session.last_activity_at
        if elapsed >= timeout:
            abandoned_at = session.last_activity_at + timeout
            self._transition(session, SessionState.ABANDONED, now=abandoned_at)
            session.abandoned_at = abandoned_at
            session.closed_reason = "USER_INACTIVE"
            self.sessions.save(session)
            if self.analytics is not None:
                self.analytics.track_event(
                    AnalyticsEventType.SESSION_ENDED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    properties={"reason": "USER_INACTIVE"},
                    created_at=abandoned_at,
                )
        return session

    def resolve_session(
        self,
        *,
        session_id: str | None = None,
        visitor_id: str | None = None,
    ) -> tuple[SessionRecord, bool]:
        """Знаходить активну сесію, відновлює її у вікні 30 хв або створює нову.

        Повертає пару `(session, resumed)`.
        """
        now = self._clock()
        if not session_id:
            return self.sessions.create(visitor_id=visitor_id, now=now), False

        existing = self.sessions.get(session_id)
        if existing is None:
            return self.sessions.create(visitor_id=visitor_id, now=now), False

        # Спочатку перевіряємо, чи не сплив 10-хвилинний тайм-аут неактивності.
        existing = self.apply_inactivity_timeout(existing, now=now)

        if existing.state == SessionState.COMPLETED:
            return self.sessions.create(
                visitor_id=visitor_id or existing.visitor_id,
                now=now,
            ), False

        if existing.state == SessionState.ABANDONED:
            recovery_window = timedelta(
                minutes=self.settings.session_recovery_window_minutes
            )
            abandoned_at = existing.abandoned_at or existing.updated_at
            if now - abandoned_at <= recovery_window:
                # Повернення у 30-хвилинному вікні: відновлюємо контекст (SESSION_RESUMED).
                self._transition(existing, SessionState.WAITING_FOR_INPUT, now=now)
                existing.abandoned_at = None
                existing.closed_reason = None
                existing.last_activity_at = now
                self.sessions.save(existing)
                if self.analytics is not None:
                    self.analytics.track_event(
                        AnalyticsEventType.SESSION_RESUMED,
                        session_id=existing.session_id,
                        visitor_id=existing.visitor_id,
                        created_at=now,
                    )
                return existing, True

            # Після 30 хв від моменту ABANDONED стартуємо нову сесію.
            return self.sessions.create(
                visitor_id=visitor_id or existing.visitor_id,
                now=now,
            ), False

        return existing, False

    def get_session_with_messages(
        self, session_id: str
    ) -> tuple[SessionRecord, list[MessageRecord]] | None:
        """Повертає актуальний стан сесії (з урахуванням тайм-ауту) та історію повідомлень."""
        session = self.sessions.get(session_id)
        if session is None:
            return None
        session = self.apply_inactivity_timeout(session)
        history = self.messages.list_by_session(session_id)
        return session, history

    def close_session(
        self,
        session_id: str,
        *,
        reason: str = "USER_CLOSED",
    ) -> SessionRecord | None:
        """Фіксує закриття віджета або завершення розмови (`USER_CLOSED` != `USER_DECLINED`)."""
        session = self.sessions.get(session_id)
        if session is None:
            return None
        now = self._clock()
        session = self.apply_inactivity_timeout(session, now=now)
        if session.state != SessionState.COMPLETED:
            self._transition(session, SessionState.COMPLETED, now=now)
        session.closed_reason = reason
        session.updated_at = now
        self.sessions.save(session)
        if self.analytics is not None:
            self.analytics.track_event(
                AnalyticsEventType.SESSION_ENDED,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                properties={"reason": reason},
                created_at=now,
            )
        return session

    @staticmethod
    def _build_lead_outcome(answer: str) -> GenerationOutcome:
        """Формує безпечну відповідь без виклику LLM для діалогу згоди та збору email."""
        return GenerationOutcome(
            answer=answer,
            status=RetrievalStatus.SUFFICIENT,
            grounded=True,
            model="lead_magnet_flow",
        )

    def _handle_lead_magnet_turn(
        self,
        *,
        session: SessionRecord,
        message: str,
        resumed: bool,
        transitions: list[str],
        now: datetime,
    ) -> ChatTurnResult | None:
        """Обробляє відповідь користувача у станах `OFFERING_MAGNET` та `CAPTURING_EMAIL`."""
        if session.state not in (
            SessionState.OFFERING_MAGNET,
            SessionState.CAPTURING_EMAIL,
        ):
            return None

        lowered = message.strip().lower()
        email_candidate = _extract_email_candidate(message)
        is_question = (
            "?" in lowered or lowered.startswith(_QUESTION_STARTERS)
        ) and not email_candidate

        # Якщо користувач поставив нове самостійне запитання — переходимо до звичайного RAG.
        if is_question:
            return None

        if session.state == SessionState.OFFERING_MAGNET:
            if _is_decline_reply(message):
                self._transition(
                    session, SessionState.WAITING_FOR_INPUT, now=now, history=transitions
                )
                session.last_activity_at = now
                self.messages.add(
                    session_id=session.session_id,
                    role="user",
                    verbatim_text=message,
                    state_at_time=session.state,
                    analytical_metadata={"event": "LEAD_MAGNET_DECLINED", "resumed": resumed},
                    now=now,
                )
                reply = (
                    "No problem at all! Let me know if you have any other questions "
                    "about DATAFOREST services or case studies."
                )
                self.messages.add(
                    session_id=session.session_id,
                    role="assistant",
                    verbatim_text=reply,
                    state_at_time=session.state,
                    grounded=True,
                    now=now,
                )
                self.sessions.save(session)
                return ChatTurnResult(
                    session=session,
                    outcome=self._build_lead_outcome(reply),
                    resumed=resumed,
                    transitions=transitions,
                )

            if _is_consent_reply(message) or email_candidate:
                self.messages.add(
                    session_id=session.session_id,
                    role="user",
                    verbatim_text=message,
                    state_at_time=SessionState.OFFERING_MAGNET,
                    analytical_metadata={"event": "LEAD_MAGNET_REQUESTED", "resumed": resumed},
                    now=now,
                )
                if self.analytics is not None:
                    self.analytics.track_event(
                        AnalyticsEventType.LEAD_MAGNET_REQUESTED,
                        session_id=session.session_id,
                        visitor_id=session.visitor_id,
                        properties={"via": "chat_consent"},
                        created_at=now,
                    )
                # Якщо користувач одразу дав згоду разом із email — доставляємо одразу.
                if email_candidate and self.lead_service is not None:
                    result = self.lead_service.deliver_lead_magnet(
                        session_id=session.session_id,
                        email=email_candidate,
                        consent=True,
                        consent_source="chat_consent",
                    )
                    updated = self.sessions.get(session.session_id) or session
                    transitions.append(updated.state.value)
                    return ChatTurnResult(
                        session=updated,
                        outcome=self._build_lead_outcome(result.message),
                        resumed=resumed,
                        transitions=transitions,
                    )

                # Інакше просимо email після явної згоди (CAPTURING_EMAIL).
                self._transition(
                    session, SessionState.CAPTURING_EMAIL, now=now, history=transitions
                )
                session.last_activity_at = now
                reply = (
                    f"Great! Please share the email address where you'd like me to send "
                    f"the {DEFAULT_LEAD_MAGNET.title}."
                )
                self.messages.add(
                    session_id=session.session_id,
                    role="assistant",
                    verbatim_text=reply,
                    state_at_time=session.state,
                    grounded=True,
                    now=now,
                )
                self.sessions.save(session)
                return ChatTurnResult(
                    session=session,
                    outcome=self._build_lead_outcome(reply),
                    resumed=resumed,
                    transitions=transitions,
                )

            return None

        # Стан CAPTURING_EMAIL: чекаємо саме на email (або відмову).
        if _is_decline_reply(message):
            self._transition(
                session, SessionState.WAITING_FOR_INPUT, now=now, history=transitions
            )
            session.last_activity_at = now
            self.messages.add(
                session_id=session.session_id,
                role="user",
                verbatim_text=message,
                state_at_time=session.state,
                analytical_metadata={"event": "EMAIL_CAPTURE_CANCELLED", "resumed": resumed},
                now=now,
            )
            reply = "No problem—I won't send an email. Feel free to ask anything else!"
            self.messages.add(
                session_id=session.session_id,
                role="assistant",
                verbatim_text=reply,
                state_at_time=session.state,
                grounded=True,
                now=now,
            )
            self.sessions.save(session)
            return ChatTurnResult(
                session=session,
                outcome=self._build_lead_outcome(reply),
                resumed=resumed,
                transitions=transitions,
            )

        self.messages.add(
            session_id=session.session_id,
            role="user",
            verbatim_text=message,
            state_at_time=SessionState.CAPTURING_EMAIL,
            analytical_metadata={"event": "EMAIL_SUBMITTED", "resumed": resumed},
            now=now,
        )

        if self.lead_service is None:
            return None

        raw_email = email_candidate or message.strip()
        result = self.lead_service.deliver_lead_magnet(
            session_id=session.session_id,
            email=raw_email,
            consent=True,
            consent_source="chat_consent",
        )
        updated = self.sessions.get(session.session_id) or session
        transitions.append(updated.state.value)

        # При невалідному email `deliver_lead_magnet` не пише повідомлення в чат — запишемо його тут.
        if result.delivery_status == "INVALID_EMAIL":
            self.messages.add(
                session_id=session.session_id,
                role="assistant",
                verbatim_text=result.message,
                state_at_time=updated.state,
                grounded=True,
                now=now,
            )

        return ChatTurnResult(
            session=updated,
            outcome=self._build_lead_outcome(result.message),
            resumed=resumed,
            transitions=transitions,
        )

    def handle_chat_turn(
        self,
        message: str,
        *,
        session_id: str | None = None,
        visitor_id: str | None = None,
        vector_store: Any = None,
        llm: Any = None,
        catalog: FallbackCatalog | None = None,
        content_type: str | None = None,
        service_category: str | None = None,
    ) -> ChatTurnResult:
        """Проводить один повний хід розмови через 14-станову машину й зберігає його в SQLite."""
        now = self._clock()
        session, resumed = self.resolve_session(
            session_id=session_id,
            visitor_id=visitor_id,
        )
        transitions: list[str] = [session.state.value]

        # 1. Якщо сесія чекає на згоду або email для Lead Magnet — обробляємо це до RAG.
        lead_turn = self._handle_lead_magnet_turn(
            session=session,
            message=message,
            resumed=resumed,
            transitions=transitions,
            now=now,
        )
        if lead_turn is not None:
            return lead_turn

        trace = TraceBuilder(
            "chat_turn",
            session_id=session.session_id,
            visitor_id=session.visitor_id,
            created_at=now,
        )
        was_qualifying = session.state == SessionState.QUALIFYING

        # 2. Аналізуємо тему й сигнали окремо від дослівного тексту користувача.
        topic_changed = detect_topic_change(session.last_topic, message, session.state)
        signals = extract_analytical_signals(message)

        if topic_changed:
            session.qualification_turns = 0

        # Оновлюємо накопичені потреби та болючі точки без дублікатів.
        session.detected_intent = signals["intent"]
        for need in signals["needs"]:
            if need not in session.detected_needs:
                session.detected_needs.append(need)
        for pain in signals["pain_points"]:
            if pain not in session.pain_points:
                session.pain_points.append(pain)
        session.last_topic = message.strip()[:200]
        session.last_activity_at = now

        # 2. Перехід у PROCESSING і збереження дослівного повідомлення користувача.
        self._transition(session, SessionState.PROCESSING, now=now, history=transitions)
        self.messages.add(
            session_id=session.session_id,
            role="user",
            verbatim_text=message,
            state_at_time=session.state,
            analytical_metadata={
                **signals,
                "topic_changed": topic_changed,
                "resumed": resumed,
            },
            now=now,
        )
        if self.analytics is not None:
            self.analytics.track_event(
                AnalyticsEventType.MESSAGE_SENT,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                trace_id=trace.trace_id,
                properties={
                    "intent": signals["intent"],
                    "topic_changed": topic_changed,
                    "resumed": resumed,
                    "message_length": len(message),
                },
                created_at=now,
            )
            if was_qualifying and not topic_changed:
                self.analytics.track_event(
                    AnalyticsEventType.FOLLOWUP_ANSWERED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"qualification_turns": session.qualification_turns},
                    created_at=now,
                )
            if topic_changed:
                self.analytics.track_event(
                    AnalyticsEventType.TOPIC_CHANGED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    created_at=now,
                )
            if signals["needs"]:
                self.analytics.track_event(
                    AnalyticsEventType.NEED_DETECTED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"needs": signals["needs"]},
                    created_at=now,
                )
            if signals["pain_points"]:
                self.analytics.track_event(
                    AnalyticsEventType.PAIN_DETECTED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"pain_points": signals["pain_points"]},
                    created_at=now,
                )

        # 3. Перехід у RETRIEVING_CONTEXT і виклик Stage 5 RAG-генератора.
        self._transition(
            session, SessionState.RETRIEVING_CONTEXT, now=now, history=transitions
        )
        already_delivered = (
            self.lead_service is not None
            and self.lead_service.contacts.has_delivered_for_session_or_visitor(
                session.session_id, session.visitor_id
            )
        )
        outcome = generate_rag_reply(
            message,
            vector_store=vector_store,
            llm=llm,
            catalog=catalog,
            content_type=content_type,
            service_category=service_category,
            settings=self.settings,
            offer_lead_magnet=not already_delivered,
        )

        # 4. Визначаємо наступні стани залежно від результату RAG.
        if outcome.status == RetrievalStatus.TECHNICAL_ERROR:
            self._transition(session, SessionState.ERROR, now=now, history=transitions)
        elif outcome.status == RetrievalStatus.SUFFICIENT:
            self._transition(
                session, SessionState.RESPONDING, now=now, history=transitions
            )
            # М'яка воронка (Stage 8.5): на 3-му (або пізнішому) запитанні пропонуємо Lead Magnet,
            # якщо його ще не пропонували й не доставляли, але не блокуємо подальший діалог.
            user_turns = sum(
                1
                for msg in self.messages.list_by_session(session.session_id)
                if msg.role == "user"
            )
            if (
                user_turns >= self.settings.soft_funnel_turn
                and not session.lead_magnet_offered
                and not already_delivered
            ):
                resolved_catalog = catalog or FallbackCatalog.from_chunks_file()
                outcome.lead_magnet_offered = True
                outcome.lead_magnet_title = resolved_catalog.lead_magnet.title
                outcome.lead_magnet_description = resolved_catalog.lead_magnet.description
                if resolved_catalog.lead_magnet.title not in outcome.answer:
                    outcome.answer = (
                        outcome.answer.rstrip()
                        + "\n\nIf you'd like a quick overview of how common business and data challenges map to "
                        f"our capabilities, I can also share our **{resolved_catalog.lead_magnet.title}**!"
                    )
                session.lead_magnet_offered = True
            self._transition(
                session, SessionState.WAITING_FOR_INPUT, now=now, history=transitions
            )
        elif outcome.status == RetrievalStatus.OFF_TOPIC:
            # Бот-радар (Stage 8.5): не витрачаємо крок кваліфікації і не пропонуємо магніт,
            # просто м'яко повертаємо користувача до робочих тем.
            self._transition(
                session, SessionState.FALLBACK, now=now, history=transitions
            )
            self._transition(
                session, SessionState.WAITING_FOR_INPUT, now=now, history=transitions
            )
        else:
            # LOW_RELEVANCE або NO_CONTEXT -> FALLBACK -> RECOMMENDING / OFFERING_MAGNET / QUALIFYING
            self._transition(
                session, SessionState.FALLBACK, now=now, history=transitions
            )
            if outcome.recommendations:
                self._transition(
                    session, SessionState.RECOMMENDING, now=now, history=transitions
                )
            if outcome.lead_magnet_offered:
                session.lead_magnet_offered = True
                self._transition(
                    session, SessionState.OFFERING_MAGNET, now=now, history=transitions
                )
            elif session.qualification_turns < self.settings.max_qualification_turns:
                session.qualification_turns += 1
                self._transition(
                    session, SessionState.QUALIFYING, now=now, history=transitions
                )
            else:
                self._transition(
                    session, SessionState.WAITING_FOR_INPUT, now=now, history=transitions
                )

        # 5. Зберігаємо відповідь асистента та фінальний стан сесії.
        self.messages.add(
            session_id=session.session_id,
            role="assistant",
            verbatim_text=outcome.answer,
            state_at_time=session.state,
            retrieval_status=outcome.status.value,
            grounded=outcome.grounded,
            analytical_metadata={
                "model": outcome.model,
                "error_type": outcome.error_type,
                "lead_magnet_offered": outcome.lead_magnet_offered,
                "recommendations_count": len(outcome.recommendations),
            },
            now=now,
        )
        self.sessions.save(session)

        # 6. Записуємо аналітичні події та трасу ходу діалогу (Stage 9).
        if self.analytics is not None:
            trace.retrieval_status = outcome.status.value
            trace.best_score = outcome.best_score
            trace.model = outcome.model
            trace.grounded = outcome.grounded
            trace.retrieval_latency_ms = outcome.retrieval_latency_ms
            trace.llm_latency_ms = outcome.llm_latency_ms
            trace.error_type = outcome.error_type
            if outcome.retrieval_latency_ms is not None:
                trace.add_span(
                    "retrieval",
                    duration_ms=outcome.retrieval_latency_ms,
                    status=outcome.status.value,
                    best_score=outcome.best_score,
                )
            if outcome.llm_latency_ms is not None:
                trace.add_span(
                    "llm_generation",
                    duration_ms=outcome.llm_latency_ms,
                    model=outcome.model,
                    grounded=outcome.grounded,
                )
            trace.metadata = {
                "final_state": session.state.value,
                "transitions": transitions,
                "sources_count": len(outcome.sources),
                "recommendations_count": len(outcome.recommendations),
                "lead_magnet_offered": outcome.lead_magnet_offered,
            }

            if outcome.status == RetrievalStatus.NO_CONTEXT:
                self.analytics.track_event(
                    AnalyticsEventType.NO_CONTEXT,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    created_at=now,
                )
            elif outcome.status == RetrievalStatus.LOW_RELEVANCE:
                self.analytics.track_event(
                    AnalyticsEventType.LOW_RELEVANCE,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"best_score": outcome.best_score},
                    created_at=now,
                )
            elif outcome.status == RetrievalStatus.OFF_TOPIC:
                self.analytics.track_event(
                    AnalyticsEventType.OFF_TOPIC,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"best_score": outcome.best_score},
                    created_at=now,
                )
            elif outcome.status == RetrievalStatus.TECHNICAL_ERROR:
                self.analytics.track_event(
                    AnalyticsEventType.TECHNICAL_ERROR,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"error_type": outcome.error_type},
                    created_at=now,
                )

            self.analytics.track_event(
                AnalyticsEventType.BOT_RESPONSE,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                trace_id=trace.trace_id,
                properties={
                    "status": outcome.status.value,
                    "grounded": outcome.grounded,
                    "model": outcome.model,
                    "state": session.state.value,
                    "sources_count": len(outcome.sources),
                    "recommendations_count": len(outcome.recommendations),
                },
                created_at=now,
            )

            if session.state == SessionState.QUALIFYING:
                self.analytics.track_event(
                    AnalyticsEventType.FOLLOWUP_ASKED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"qualification_turns": session.qualification_turns},
                    created_at=now,
                )
            if outcome.recommendations:
                self.analytics.track_event(
                    AnalyticsEventType.SERVICE_RECOMMENDED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={
                        "count": len(outcome.recommendations),
                        "titles": [rec.title for rec in outcome.recommendations],
                    },
                    created_at=now,
                )
            if outcome.lead_magnet_offered:
                self.analytics.track_event(
                    AnalyticsEventType.LEAD_MAGNET_OFFERED,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    trace_id=trace.trace_id,
                    properties={"title": outcome.lead_magnet_title},
                    created_at=now,
                )

            self.analytics.record_trace(trace.build())

        return ChatTurnResult(
            session=session,
            outcome=outcome,
            resumed=resumed,
            topic_changed=topic_changed,
            transitions=transitions,
        )
