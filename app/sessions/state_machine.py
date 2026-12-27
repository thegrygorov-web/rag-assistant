"""Stage 6: Explicit 14-state conversation state machine (v2.1).

Defines all 14 allowed states of a visitor session and validates every
transition so the conversation flow stays predictable and auditable.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from enum import Enum  # Стандартний спосіб створити фіксований список дозволених станів


class SessionState(str, Enum):
    """Усі 14 станів життєвого циклу сесії згідно зі специфікацією v2.1."""

    INITIALIZED = "INITIALIZED"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    PROCESSING = "PROCESSING"
    RETRIEVING_CONTEXT = "RETRIEVING_CONTEXT"
    RESPONDING = "RESPONDING"
    QUALIFYING = "QUALIFYING"
    FALLBACK = "FALLBACK"
    RECOMMENDING = "RECOMMENDING"
    OFFERING_MAGNET = "OFFERING_MAGNET"
    CAPTURING_EMAIL = "CAPTURING_EMAIL"
    DELIVERING_RESOURCE = "DELIVERING_RESOURCE"
    ABANDONED = "ABANDONED"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


# Стани, у яких бот очікує на відповідь відвідувача (тут діє тайм-аут неактивності 10 хв).
WAITING_STATES: frozenset[SessionState] = frozenset(
    {
        SessionState.WAITING_FOR_INPUT,
        SessionState.QUALIFYING,
        SessionState.OFFERING_MAGNET,
        SessionState.CAPTURING_EMAIL,
    }
)


# Таблиця дозволених переходів: ключ — поточний стан, значення — куди з нього можна перейти.
ALLOWED_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.INITIALIZED: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.WAITING_FOR_INPUT: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.PROCESSING: frozenset(
        {
            SessionState.RETRIEVING_CONTEXT,
            SessionState.QUALIFYING,
            SessionState.CAPTURING_EMAIL,
            SessionState.DELIVERING_RESOURCE,
            SessionState.RESPONDING,
            SessionState.FALLBACK,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.RETRIEVING_CONTEXT: frozenset(
        {
            SessionState.RESPONDING,
            SessionState.FALLBACK,
            SessionState.QUALIFYING,
            SessionState.ERROR,
        }
    ),
    SessionState.RESPONDING: frozenset(
        {
            SessionState.WAITING_FOR_INPUT,
            SessionState.QUALIFYING,
            SessionState.RECOMMENDING,
            SessionState.OFFERING_MAGNET,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.QUALIFYING: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.WAITING_FOR_INPUT,
            SessionState.RECOMMENDING,
            SessionState.OFFERING_MAGNET,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.FALLBACK: frozenset(
        {
            SessionState.RECOMMENDING,
            SessionState.OFFERING_MAGNET,
            SessionState.QUALIFYING,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ERROR,
        }
    ),
    SessionState.RECOMMENDING: frozenset(
        {
            SessionState.OFFERING_MAGNET,
            SessionState.QUALIFYING,
            SessionState.WAITING_FOR_INPUT,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.OFFERING_MAGNET: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.CAPTURING_EMAIL,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.CAPTURING_EMAIL: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.DELIVERING_RESOURCE,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
    ),
    SessionState.DELIVERING_RESOURCE: frozenset(
        {
            SessionState.COMPLETED,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ERROR,
        }
    ),
    SessionState.ABANDONED: frozenset(
        {
            # Повернення протягом 30 хв відновлює контекст сесії (SESSION_RESUMED).
            SessionState.WAITING_FOR_INPUT,
            SessionState.PROCESSING,
            SessionState.COMPLETED,
        }
    ),
    SessionState.COMPLETED: frozenset(),
    SessionState.ERROR: frozenset(
        {
            SessionState.PROCESSING,
            SessionState.WAITING_FOR_INPUT,
            SessionState.ABANDONED,
            SessionState.COMPLETED,
        }
    ),
}


class InvalidStateTransitionError(ValueError):
    """Помилка, яка виникає при спробі зробити заборонений перехід між станами."""


def can_transition(current: SessionState, target: SessionState) -> bool:
    """Перевіряє, чи дозволений перехід зі стану `current` у стан `target`."""
    if current == target:
        return True
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def validate_transition(current: SessionState, target: SessionState) -> SessionState:
    """Підтверджує перехід або кидає `InvalidStateTransitionError`, якщо він заборонений."""
    if not can_transition(current, target):
        raise InvalidStateTransitionError(
            f"Transition from {current.value} to {target.value} is not allowed."
        )
    return target
