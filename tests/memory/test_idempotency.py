"""Slide 7 and Zoom 1: the idempotency key makes a repeated request harmless (D4)."""

import asyncio

import pytest
from harness import TEST_API_KEY, Platform
from invariants import assert_safety

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _funded(platform: Platform, balance: int = 10_000) -> str:
    """Open a funded card and return its token."""
    platform.bank.open_account(CARD, balance_cents=balance)
    return await platform.sdk.tokenize(CARD)


async def test_repeated_authorization_reserves_once(platform: Platform):
    """The same key twice: one payment, one hold, the stored answer the second time."""
    token = await _funded(platform)

    first = await platform.sdk.authorize("rides", token, 4_000, key="K1")
    second = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert first == second
    assert platform.bank.account(CARD).available_cents == 6_000
    assert len(await platform.ledger_store.payments()) == 1
    await assert_safety(platform)


async def test_same_key_different_body_is_refused(platform: Platform):
    """The same key with another amount is a different request: 409, nothing executed."""
    token = await _funded(platform)
    await platform.sdk.authorize("rides", token, 4_000, key="K1")

    response = await platform.gateway.post(
        "/payments",
        headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: "K1"},
        json={"merchant_id": "rides", "card_token": token, "amount_cents": 5_000},
    )

    assert response.status_code == 409
    assert platform.bank.account(CARD).available_cents == 6_000
    assert len(await platform.ledger_store.payments()) == 1


async def test_concurrent_requests_with_same_key_reserve_once(platform: Platform):
    """Two simultaneous requests with one key: one hold, the same payment for both."""
    token = await _funded(platform)

    a, b = await asyncio.gather(
        platform.sdk.authorize("rides", token, 4_000, key="K1"),
        platform.sdk.authorize("rides", token, 4_000, key="K1"),
    )

    assert a.payment_id == b.payment_id
    assert {a.state, b.state} == {PaymentState.AUTHORIZED}
    assert platform.bank.account(CARD).available_cents == 6_000
    await assert_safety(platform)


async def test_repeated_capture_posts_once(platform: Platform):
    """The same capture key twice: one debit at the bank, one ledger transaction."""
    token = await _funded(platform)
    payment = await platform.sdk.authorize("rides", token, 4_000, key="K1")

    await platform.sdk.capture(payment.payment_id, 4_000, key="K2")
    again = await platform.sdk.capture(payment.payment_id, 4_000, key="K2")

    assert again.state is PaymentState.CAPTURED
    assert platform.bank.account(CARD).balance_cents == 6_000
    assert len(await platform.ledger_store.entries()) == 2
    await assert_safety(platform)


async def test_second_capture_with_new_key_is_refused(platform: Platform):
    """A captured payment refuses another capture key: 409, the bank untouched."""
    token = await _funded(platform)
    payment = await platform.sdk.authorize("rides", token, 4_000, key="K1")
    await platform.sdk.capture(payment.payment_id, 4_000, key="K2")

    response = await platform.gateway.post(
        f"/payments/{payment.payment_id}/capture",
        headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: "K3"},
        json={"amount_cents": 4_000},
    )

    assert response.status_code == 409
    assert platform.bank.account(CARD).balance_cents == 6_000
    assert len(await platform.ledger_store.entries()) == 2
