"""Zoom 3 and the per-account lock (D6, D7, D8)."""

import asyncio

import httpx
import pytest
from harness import Platform
from invariants import assert_safety

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


def _apply(balance: float, operation: str) -> float:
    """The two updates of the book's example: deposit 100, or add 1% interest."""
    return balance + 100 if operation == "deposit" else round(balance * 1.01, 2)


def test_without_total_order_replicas_diverge():
    """Zoom 3, the book's example: two replicas apply the same two updates in different orders."""
    replica_a = _apply(_apply(1_000, "deposit"), "interest")
    replica_b = _apply(_apply(1_000, "interest"), "deposit")

    assert (replica_a, replica_b) == (1_111, 1_110)


def test_with_the_log_order_replicas_agree():
    """With one order for everybody (the ledger's seq), every replica ends the same."""
    log = ["deposit", "interest"]  # the order the primary assigned
    replicas = []
    for _ in range(5):
        balance = 1_000.0
        for operation in log:
            balance = _apply(balance, operation)
        replicas.append(balance)

    assert set(replicas) == {1_111}


async def _merchant_with(platform: Platform, amount: int, merchant: str = "rides") -> None:
    """Capture ``amount`` for ``merchant``: its ledger balance becomes ``amount``."""
    token = await platform.sdk.tokenize(CARD)
    payment = await platform.sdk.authorize(merchant, token, amount, key=f"A-{merchant}-{amount}")
    await platform.sdk.capture(payment.payment_id, amount, key=f"C-{merchant}-{amount}")


async def test_two_payouts_for_the_same_money_one_wins(platform: Platform):
    """Two simultaneous debits on one account with balance for one: one passes, one is refused."""
    platform.bank.open_account(CARD, 10_000)
    await _merchant_with(platform, 4_000)

    results = await asyncio.gather(
        platform.sdk.payout("rides", 4_000, key="P1"),
        platform.sdk.payout("rides", 4_000, key="P2"),
        return_exceptions=True,
    )

    refused = [r for r in results if isinstance(r, httpx.HTTPStatusError)]
    assert len(refused) == 1 and refused[0].response.status_code == 409
    assert await platform.ledger_store.balance("merchant:rides") == 0
    await assert_safety(platform)


async def test_frozen_lock_holder_is_refused_by_its_old_token(platform: Platform):
    """The holder freezes past its lease; another writes; the old one is refused by version."""
    platform.bank.open_account(CARD, 10_000)
    await _merchant_with(platform, 4_000)
    platform.orchestrator._lock_ttl_s = 0.05
    platform.orchestrator.paused_after_lock_s = 0.2  # longer than the lease

    frozen = asyncio.create_task(platform.orchestrator.payout("rides", 1_000, "FROZEN"))
    await asyncio.sleep(0.1)  # the lease ran out meanwhile
    platform.orchestrator.paused_after_lock_s = 0
    await platform.orchestrator.payout("rides", 1_000, "TAKER")

    with pytest.raises(Exception, match="token"):
        await frozen
    assert await platform.ledger_store.balance("merchant:rides") == 3_000


async def test_postings_of_one_merchant_take_turns(platform: Platform):
    """Every posting locks the merchant: concurrent captures all succeed, one at a time."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    payments = [await platform.sdk.authorize("rides", token, 1_000, key=f"A{i}") for i in range(5)]
    grants_before = platform.locks.grants

    await asyncio.gather(
        *(platform.sdk.capture(p.payment_id, 1_000, key=f"C{i}") for i, p in enumerate(payments))
    )

    assert platform.locks.grants - grants_before == 5
    assert await platform.ledger_store.balance("merchant:rides") == 5_000
    await assert_safety(platform)
