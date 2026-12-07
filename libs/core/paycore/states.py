"""Payment state machine.

Every service uses the same table, so a transition refused in one place is
refused everywhere. Final states are the ones a payment must eventually reach
(the liveness requirement of the project).
"""

from enum import StrEnum

from paycore.errors import InvalidTransitionError


class PaymentState(StrEnum):
    """States of a payment, from the request to its final outcome."""

    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    CAPTURED = "CAPTURED"
    DECLINED = "DECLINED"
    UNKNOWN = "UNKNOWN"
    EXPIRED = "EXPIRED"
    RELEASED = "RELEASED"
    REFUNDED = "REFUNDED"


_ALLOWED: dict[PaymentState, frozenset[PaymentState]] = {
    PaymentState.PENDING: frozenset(
        {PaymentState.AUTHORIZED, PaymentState.DECLINED, PaymentState.UNKNOWN}
    ),
    PaymentState.UNKNOWN: frozenset({PaymentState.AUTHORIZED, PaymentState.DECLINED}),
    PaymentState.AUTHORIZED: frozenset(
        {PaymentState.CAPTURED, PaymentState.RELEASED, PaymentState.EXPIRED}
    ),
    PaymentState.CAPTURED: frozenset({PaymentState.REFUNDED}),
    PaymentState.DECLINED: frozenset(),
    PaymentState.EXPIRED: frozenset(),
    PaymentState.RELEASED: frozenset(),
    PaymentState.REFUNDED: frozenset(),
}

FINAL_STATES: frozenset[PaymentState] = frozenset(
    {
        PaymentState.CAPTURED,
        PaymentState.DECLINED,
        PaymentState.EXPIRED,
        PaymentState.RELEASED,
        PaymentState.REFUNDED,
    }
)


def can_transition(current: PaymentState, target: PaymentState) -> bool:
    """Tell whether a payment in ``current`` may move to ``target``."""
    return target in _ALLOWED[current]


def assert_transition(current: PaymentState, target: PaymentState) -> None:
    """Raise :class:`InvalidTransitionError` when the move is not allowed."""
    if not can_transition(current, target):
        raise InvalidTransitionError(f"{current} -> {target} is not allowed")
