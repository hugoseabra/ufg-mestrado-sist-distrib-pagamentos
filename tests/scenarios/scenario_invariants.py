"""Invariants checked after every container scenario, read from the real stores."""

import asyncpg
from stack import Stack

from paycore.states import FINAL_STATES


async def assert_safety(stack: Stack) -> None:
    """Double entry in PostgreSQL, one transaction per key, the bank's hold arithmetic."""
    conn = await asyncpg.connect(stack.ledger_dsn)
    try:
        debits, credits = await conn.fetchrow(
            "SELECT COALESCE(SUM(amount_cents) FILTER (WHERE direction = 'debit'), 0),"
            " COALESCE(SUM(amount_cents) FILTER (WHERE direction = 'credit'), 0) FROM entries"
        )
        assert debits == credits, "ledger debits and credits differ"
        shared = await conn.fetchval(
            "SELECT count(*) FROM (SELECT transaction_id FROM idempotency_keys"
            " GROUP BY transaction_id HAVING count(*) > 1) AS s"
        )
        assert shared == 0, "one transaction served two keys"
    finally:
        await conn.close()

    for account in (await stack.bank.get("/bank/accounts")).json():
        assert account["available_cents"] == account["balance_cents"] - account["held_cents"]


async def assert_reached_final_state(stack: Stack, payment_id: str) -> None:
    """Check the liveness requirement for one payment."""
    response = await stack.gateway.get(
        f"/payments/{payment_id}", headers={"X-Api-Key": stack.sdk._api_key}
    )
    assert response.json()["state"] in FINAL_STATES


async def assert_replicas_agree(timeout_s: float = 15.0) -> None:
    """Every ledger node has the same entries, in the same order (once replication caught up)."""
    import asyncio
    import time

    import ledger_nodes

    if not ledger_nodes.available():
        return
    deadline = time.monotonic() + timeout_s
    while True:
        logs = [await ledger_nodes.entries_on(node) for node in ledger_nodes.NODES]
        answered = [log for log in logs if log is not None]
        if len(answered) == len(logs) and all(log == answered[0] for log in answered):
            return
        if time.monotonic() > deadline:
            raise AssertionError("ledger replicas disagree on their entries")
        await asyncio.sleep(0.5)
