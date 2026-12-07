"""Invariants checked after every scenario.

The first three are safety properties (nothing bad happened); the last one is
the liveness property (the payment reached a final state).
"""

from harness import Platform

from paycore.contracts import Direction
from paycore.states import FINAL_STATES


async def assert_safety(platform: Platform) -> None:
    """Check double entry, one transaction per key and the bank's hold arithmetic."""
    entries = await platform.ledger_store.entries()
    debits = sum(e.amount_cents for e in entries if e.direction is Direction.DEBIT)
    credits = sum(e.amount_cents for e in entries if e.direction is Direction.CREDIT)
    assert debits == credits, "ledger debits and credits differ"

    transactions = list((await platform.ledger_store.transactions_by_key()).values())
    assert len(transactions) == len(set(transactions)), "one transaction served two keys"

    for account in platform.bank.accounts():
        assert account.available_cents == account.balance_cents - account.held_cents


async def assert_reached_final_state(platform: Platform, payment_id: str) -> None:
    """Check the liveness requirement for one payment."""
    assert (await platform.ledger_store.get_payment(payment_id)).state in FINAL_STATES
