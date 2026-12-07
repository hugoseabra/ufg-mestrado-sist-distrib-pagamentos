"""Slide 6: a ride paid end to end (authorize 40, capture 40)."""

import pytest
from harness import TEST_API_KEY, Platform
from invariants import assert_reached_final_state, assert_safety

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER, Direction
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def test_ride_authorize_and_capture(platform: Platform):
    """Slide 6: authorize 40 with key K1, then capture 40 with key K2."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)

    authorized = await platform.sdk.authorize(
        merchant_id="rides", card_token=token, amount_cents=4_000, key="K1"
    )

    assert authorized.state is PaymentState.AUTHORIZED
    account = platform.bank.account(CARD)
    assert (account.balance_cents, account.available_cents) == (10_000, 6_000)
    assert await platform.ledger_store.entries() == []

    captured = await platform.sdk.capture(authorized.payment_id, amount_cents=4_000, key="K2")

    assert captured.state is PaymentState.CAPTURED
    account = platform.bank.account(CARD)
    assert (account.balance_cents, account.available_cents) == (6_000, 6_000)
    assert [
        (e.seq, e.account_id, e.direction, e.amount_cents)
        for e in await platform.ledger_store.entries()
    ] == [
        (1, "clearing:bank", Direction.DEBIT, 4_000),
        (2, "merchant:rides", Direction.CREDIT, 4_000),
    ]
    await assert_safety(platform)
    await assert_reached_final_state(platform, authorized.payment_id)


async def test_authorization_is_declined_when_funds_are_insufficient(platform: Platform):
    """The bank refuses the hold: the payment ends DECLINED and nothing is posted."""
    platform.bank.open_account(CARD, balance_cents=3_000)
    token = await platform.sdk.tokenize(CARD)

    declined = await platform.sdk.authorize(
        merchant_id="rides", card_token=token, amount_cents=4_000, key="K1"
    )

    assert declined.state is PaymentState.DECLINED
    assert platform.bank.account(CARD).available_cents == 3_000
    assert await platform.ledger_store.entries() == []
    await assert_safety(platform)
    await assert_reached_final_state(platform, declined.payment_id)


async def test_gateway_refuses_money_movement_without_idempotency_key(platform: Platform):
    """Contract guard: a request that moves money must carry its own key."""
    response = await platform.gateway.post(
        "/payments",
        headers={API_KEY_HEADER: TEST_API_KEY},
        json={"merchant_id": "rides", "card_token": "tok", "amount_cents": 4_000},
    )

    assert response.status_code == 400
    assert await platform.ledger_store.transactions_by_key() == {}


async def test_gateway_refuses_unknown_api_key(platform: Platform):
    """Authentication: an unknown merchant key never reaches the payment service."""
    response = await platform.gateway.post(
        "/payments",
        headers={API_KEY_HEADER: "not-a-key", IDEMPOTENCY_HEADER: "K1"},
        json={"merchant_id": "rides", "card_token": "tok", "amount_cents": 4_000},
    )

    assert response.status_code == 401
    assert await platform.ledger_store.transactions_by_key() == {}


async def test_capture_of_declined_payment_does_not_touch_bank(platform: Platform):
    """A capture the state machine refuses is stopped before the bank is called."""
    platform.bank.open_account(CARD, balance_cents=3_000)
    token = await platform.sdk.tokenize(CARD)
    declined = await platform.sdk.authorize(
        merchant_id="rides", card_token=token, amount_cents=4_000, key="K1"
    )

    response = await platform.gateway.post(
        f"/payments/{declined.payment_id}/capture",
        headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: "K2"},
        json={"amount_cents": 4_000},
    )

    assert response.status_code == 409
    assert platform.bank.account(CARD).balance_cents == 3_000
    assert await platform.ledger_store.entries() == []
    await assert_safety(platform)
