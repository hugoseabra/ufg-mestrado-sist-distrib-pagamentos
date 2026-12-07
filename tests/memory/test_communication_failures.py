"""Zoom 1 and failure 3: replies that never arrive (D4, D9)."""

import pytest
from harness import Platform
from invariants import assert_safety

from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _authorized(platform: Platform) -> str:
    """A funded card with 40 reserved; returns the payment id."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)
    return (await platform.sdk.authorize("rides", token, 4_000, key="K1")).payment_id


async def test_lost_reply_does_not_debit_twice(platform: Platform):
    """Zoom 1: the capture reply is lost; resending with K2 returns the stored result."""
    payment_id = await _authorized(platform)
    platform.gateway_breakpoints.arm_name("gateway.drop_reply")

    captured = await platform.sdk.capture(payment_id, 4_000, key="K2")

    assert captured.state is PaymentState.CAPTURED
    assert platform.sdk.attempts == 2  # the first reply was lost, the resend got the result
    assert platform.bank.account(CARD).balance_cents == 6_000
    assert len(await platform.ledger_store.entries()) == 2
    await assert_safety(platform)


async def test_bank_timeout_goes_unknown_then_retry_settles(platform: Platform):
    """Failure 3: the bank reserves but its answer is late; UNKNOWN, then the retry settles once."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)
    platform.bank_faults.arm_mode("authorize", "lose_reply", seconds=0.5)

    first = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert first.state is PaymentState.UNKNOWN
    assert platform.bank.account(CARD).available_cents == 6_000  # the bank did reserve

    settled = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert settled.state is PaymentState.AUTHORIZED
    assert settled.payment_id == first.payment_id
    assert platform.bank.account(CARD).available_cents == 6_000  # and only once
    await assert_safety(platform)


async def test_capture_without_bank_answer_is_a_timeout_and_the_retry_captures_once(
    platform: Platform,
):
    """The bank debits but its answer is late: 504, not a crash; the same key captures once."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)
    payment = await platform.sdk.authorize("rides", token, 4_000, key="K1")
    platform.bank_faults.arm_mode("capture", "lose_reply", seconds=0.5)

    response = await platform.gateway.post(
        f"/payments/{payment.payment_id}/capture",
        headers=platform.sdk._headers("K2"),
        json={"amount_cents": 4_000},
    )

    assert response.status_code == 504
    stored = await platform.ledger_store.get_payment(payment.payment_id)
    assert stored.state is PaymentState.AUTHORIZED  # nothing recorded without the answer

    captured = await platform.sdk.capture(payment.payment_id, 4_000, key="K2")

    assert captured.state is PaymentState.CAPTURED
    assert platform.bank.account(CARD).balance_cents == 6_000  # debited once
    await assert_safety(platform)


async def test_request_lost_on_the_way_goes_unknown_then_retry_reserves(platform: Platform):
    """The request never reached the bank: UNKNOWN, and the retry reserves for the first time."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)
    platform.bank_faults.arm_mode("authorize", "drop", seconds=0.5)

    first = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert first.state is PaymentState.UNKNOWN
    assert platform.bank.account(CARD).available_cents == 10_000

    settled = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert settled.state is PaymentState.AUTHORIZED
    assert platform.bank.account(CARD).available_cents == 6_000
