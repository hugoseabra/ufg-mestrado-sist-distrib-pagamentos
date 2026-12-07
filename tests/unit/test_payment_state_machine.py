"""Unit tests for the payment state machine (local rule, no I/O)."""

import pytest

from paycore.errors import InvalidTransitionError
from paycore.states import FINAL_STATES, PaymentState, assert_transition, can_transition


def test_authorized_payment_can_be_captured():
    """A hold that exists can be turned into a debit."""
    assert can_transition(PaymentState.AUTHORIZED, PaymentState.CAPTURED)


def test_pending_payment_cannot_be_captured_without_authorization():
    """Capture needs a hold first: PENDING never jumps straight to CAPTURED."""
    assert not can_transition(PaymentState.PENDING, PaymentState.CAPTURED)


def test_captured_payment_cannot_go_back_to_authorized():
    """Money that left the account is never undone, only refunded."""
    with pytest.raises(InvalidTransitionError):
        assert_transition(PaymentState.CAPTURED, PaymentState.AUTHORIZED)


def test_unknown_outcome_is_not_a_final_state():
    """Liveness: a payment in UNKNOWN still has to reach a final state."""
    assert PaymentState.UNKNOWN not in FINAL_STATES
    assert PaymentState.PENDING not in FINAL_STATES
    assert PaymentState.CAPTURED in FINAL_STATES
