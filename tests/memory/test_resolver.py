"""Failure 2 and the resolver: payments left PENDING or UNKNOWN reach a final state (D12)."""

import pytest
from harness import Platform
from invariants import assert_safety

from paycore.states import PaymentState
from payments.orchestrator import AFTER_BANK_AUTHORIZE

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _token(platform: Platform, balance: int = 10_000) -> str:
    """Open a funded card and return its token."""
    platform.bank.open_account(CARD, balance_cents=balance)
    return await platform.sdk.tokenize(CARD)


async def test_crash_after_bank_approval_is_settled_by_resolver(platform: Platform):
    """Failure 2: payments dies between bank approval and ledger write; the resolver finishes."""
    token = await _token(platform)
    platform.payments_breakpoints.arm_name(AFTER_BANK_AUTHORIZE)
    platform.sdk._retries = 0  # the app gives up: only the resolver can finish the payment

    response = await platform.gateway.post(
        "/payments",
        headers=platform.sdk._headers("K1"),
        json={"merchant_id": "rides", "card_token": token, "amount_cents": 4_000},
    )
    assert response.status_code == 500
    [stuck] = await platform.ledger_store.payments()
    assert stuck.state is PaymentState.PENDING
    assert platform.bank.account(CARD).available_cents == 6_000  # the bank did reserve

    settled = await platform.resolver.run_once(older_than_s=0)

    assert [p.state for p in settled] == [PaymentState.AUTHORIZED]
    assert (await platform.ledger_store.get_payment(stuck.payment_id)).provider_reference
    assert platform.bank.account(CARD).available_cents == 6_000  # same hold, not a new one
    await assert_safety(platform)


async def test_pending_the_bank_never_saw_is_declined(platform: Platform):
    """A payment written PENDING whose request never reached the bank ends DECLINED."""
    token = await _token(platform)
    platform.bank_faults.arm_mode("authorize", "drop", seconds=0.5)
    unknown = await platform.sdk.authorize("rides", token, 4_000, key="K1")
    assert unknown.state is PaymentState.UNKNOWN

    settled = await platform.resolver.run_once(older_than_s=0)

    assert [p.state for p in settled] == [PaymentState.DECLINED]
    assert platform.bank.account(CARD).available_cents == 10_000


async def test_unknown_stays_unknown_while_bank_is_silent(platform: Platform):
    """If the bank cannot answer the status query either, nothing is assumed."""
    token = await _token(platform)
    platform.bank_faults.arm_mode("authorize", "lose_reply", seconds=0.5)
    unknown = await platform.sdk.authorize("rides", token, 4_000, key="K1")
    platform.bank_faults.arm_mode("lookup", "drop", seconds=0.5)

    settled = await platform.resolver.run_once(older_than_s=0)

    assert [p.state for p in settled] == [PaymentState.UNKNOWN]
    assert (await platform.ledger_store.get_payment(unknown.payment_id)).state is (
        PaymentState.UNKNOWN
    )


async def test_resolver_ignores_recent_payments(platform: Platform):
    """A payment still in flight is not touched: only those older than the threshold."""
    token = await _token(platform)
    platform.bank_faults.arm_mode("authorize", "drop", seconds=0.5)
    await platform.sdk.authorize("rides", token, 4_000, key="K1")

    assert await platform.resolver.run_once(older_than_s=3600) == []
