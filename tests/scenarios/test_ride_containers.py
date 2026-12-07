"""Slide 6: a ride paid end to end, with every service in its own container.

The notification is checked in ``test_async_containers``; here, the entry is
confirmed on at least 3 of the 5 ledger nodes.
"""

import uuid

import asyncpg
import ledger_nodes
import pytest
from scenario_invariants import assert_reached_final_state, assert_safety
from stack import Stack

from paycore.states import PaymentState

pytestmark = pytest.mark.anyio


async def test_ride_authorize_and_capture(stack: Stack, say):
    """Slide 6: authorize 40 with key K1, then capture 40 with key K2."""
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    run = uuid.uuid4().hex[:8]
    (
        await stack.bank.post("/bank/accounts", json={"card_number": card, "balance_cents": 10_000})
    ).raise_for_status()
    token = await stack.sdk.tokenize(card)
    say("a corrida pede: autoriza 40 com a chave K1")

    authorized = await stack.sdk.authorize(
        merchant_id=f"rides-{run}", card_token=token, amount_cents=4_000, key=f"K1-{run}"
    )

    assert authorized.state is PaymentState.AUTHORIZED
    account = (await stack.bank.get(f"/bank/accounts/{card}")).json()
    assert (account["balance_cents"], account["available_cents"]) == (10_000, 6_000)

    balance, available = account["balance_cents"], account["available_cents"]
    say(f"autorizado; no banco: saldo {balance}, livre {available}")
    say("a corrida termina: captura 40 com a chave K2")
    captured = await stack.sdk.capture(authorized.payment_id, amount_cents=4_000, key=f"K2-{run}")

    assert captured.state is PaymentState.CAPTURED
    account = (await stack.bank.get(f"/bank/accounts/{card}")).json()
    assert (account["balance_cents"], account["available_cents"]) == (6_000, 6_000)

    conn = await asyncpg.connect(stack.ledger_dsn)
    try:
        rows = await conn.fetch(
            "SELECT account_id, direction, amount_cents FROM entries"
            " WHERE transaction_id LIKE $1 || '%' ORDER BY seq",
            authorized.payment_id,
        )
    finally:
        await conn.close()
    assert [tuple(r) for r in rows] == [
        ("clearing:bank", "debit", 4_000),
        (f"merchant:rides-{run}", "credit", 4_000),
    ]
    copies = await ledger_nodes.nodes_with(authorized.payment_id)
    say(f"capturado; lançamento débito/crédito de 40 presente em {copies} de 5 nós")
    assert copies >= 3
    await assert_safety(stack)
    await assert_reached_final_state(stack, authorized.payment_id)
