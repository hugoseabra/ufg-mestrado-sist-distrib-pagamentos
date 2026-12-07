"""Zoom 2: reserve without debiting; release, expire, capture less, refund (D18)."""

import pytest
from harness import TEST_API_KEY, Platform
from invariants import assert_reached_final_state, assert_safety

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER, Direction
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _authorized(platform: Platform) -> str:
    """A card with 100 and 40 reserved; returns the payment id."""
    platform.bank.open_account(CARD, balance_cents=10_000)
    token = await platform.sdk.tokenize(CARD)
    return (await platform.sdk.authorize("rides", token, 4_000, key="K1")).payment_id


async def _post(platform: Platform, path: str, key: str, body: dict) -> int:
    """POST through the gateway and return the status code."""
    response = await platform.gateway.post(
        path, headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: key}, json=body
    )
    return response.status_code


async def test_hold_reserves_without_debiting(platform: Platform):
    """Zoom 2: available = balance - holds; nothing is debited and nothing is posted."""
    payment_id = await _authorized(platform)

    account = platform.bank.account(CARD)
    assert (account.balance_cents, account.held_cents, account.available_cents) == (
        10_000,
        4_000,
        6_000,
    )
    assert await platform.ledger_store.entries() == []
    assert (await platform.ledger_store.get_payment(payment_id)).hold_expires_at is not None


async def test_hold_expires_when_app_dies(platform: Platform):
    """Failure 7: the app never captures; the hold expires, the bank frees it, EXPIRED."""
    payment_id = await _authorized(platform)
    platform.bank.advance_clock(platform.bank.hold_ttl_s + 1)

    settled = await platform.resolver.run_once(older_than_s=0)

    assert [p.state for p in settled] == [PaymentState.EXPIRED]
    assert platform.bank.account(CARD).available_cents == 10_000
    await assert_reached_final_state(platform, payment_id)
    await assert_safety(platform)


async def test_capture_after_expiry_needs_a_new_charge(platform: Platform):
    """Failure 9: a late capture is refused and the payment expires; a new charge works."""
    payment_id = await _authorized(platform)
    platform.bank.advance_clock(platform.bank.hold_ttl_s + 1)

    assert (
        await _post(platform, f"/payments/{payment_id}/capture", "K2", {"amount_cents": 4_000})
        == 422
    )
    assert (await platform.ledger_store.get_payment(payment_id)).state is PaymentState.EXPIRED

    token = await platform.sdk.tokenize(CARD)
    again = await platform.sdk.authorize("rides", token, 4_000, key="K3")
    captured = await platform.sdk.capture(again.payment_id, 4_000, key="K4")
    assert captured.state is PaymentState.CAPTURED
    assert platform.bank.account(CARD).balance_cents == 6_000
    await assert_safety(platform)


async def test_partial_capture_debits_32_and_releases_8(platform: Platform):
    """Hold 40, capture 32: the ledger posts 32 and the card has 8 back."""
    payment_id = await _authorized(platform)

    captured = await platform.sdk.capture(payment_id, 3_200, key="K2")

    assert captured.captured_cents == 3_200
    account = platform.bank.account(CARD)
    assert (account.balance_cents, account.available_cents) == (6_800, 6_800)
    assert [(e.direction, e.amount_cents) for e in await platform.ledger_store.entries()] == [
        (Direction.DEBIT, 3_200),
        (Direction.CREDIT, 3_200),
    ]
    await assert_safety(platform)


async def test_capture_above_hold_is_refused(platform: Platform):
    """A capture larger than the reservation is refused; the hold stays."""
    payment_id = await _authorized(platform)

    assert (
        await _post(platform, f"/payments/{payment_id}/capture", "K2", {"amount_cents": 4_001})
        == 422
    )
    assert (await platform.ledger_store.get_payment(payment_id)).state is PaymentState.AUTHORIZED
    assert platform.bank.account(CARD).available_cents == 6_000


async def test_release_cancels_the_ride(platform: Platform):
    """The ride is cancelled: the hold is released and the payment ends RELEASED."""
    payment_id = await _authorized(platform)

    released = await platform.sdk.release(payment_id, key="K2")

    assert released.state is PaymentState.RELEASED
    assert platform.bank.account(CARD).available_cents == 10_000
    await assert_reached_final_state(platform, payment_id)


async def test_refund_returns_money_and_reverses_the_entries(platform: Platform):
    """A refund credits the card and posts the reverse transaction; never above captured."""
    payment_id = await _authorized(platform)
    await platform.sdk.capture(payment_id, 4_000, key="K2")

    assert (
        await _post(platform, f"/payments/{payment_id}/refund", "K3", {"amount_cents": 4_001})
        == 409
    )
    refunded = await platform.sdk.refund(payment_id, 4_000, key="K4")

    assert refunded.state is PaymentState.REFUNDED
    assert platform.bank.account(CARD).balance_cents == 10_000
    assert len(await platform.ledger_store.entries()) == 4
    await assert_safety(platform)
