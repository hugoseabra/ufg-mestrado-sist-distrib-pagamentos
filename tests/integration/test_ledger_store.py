"""The same contract tests run against every ledger store adapter.

The PostgreSQL variant needs ``LEDGER_DSN`` (``make pg-up`` provides one) and
is skipped without it.
"""

import os
import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest

from ledger.memory_or_pg import open_store
from paycore.contracts import Direction, NewPayment, Posting
from paycore.errors import InvalidTransitionError, UnbalancedTransactionError
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

DSN = os.environ.get("LEDGER_DSN")


def _payment() -> NewPayment:
    """Build a new payment with unique identifiers."""
    suffix = uuid.uuid4().hex
    return NewPayment(
        payment_id=f"pay_{suffix}",
        idempotency_key=f"K1_{suffix}",
        merchant_id="rides",
        card_token="tok_test",
        amount_cents=4_000,
    )


def _postings(debit: int = 4_000, credit: int = 4_000) -> list[Posting]:
    """Postings of a capture: clearing account to merchant."""
    return [
        Posting(account_id="clearing:bank", direction=Direction.DEBIT, amount_cents=debit),
        Posting(account_id="merchant:rides", direction=Direction.CREDIT, amount_cents=credit),
    ]


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "postgres",
            marks=[
                pytest.mark.postgres,
                pytest.mark.skipif(DSN is None, reason="LEDGER_DSN not set"),
            ],
        ),
    ]
)
async def store(request: pytest.FixtureRequest) -> AsyncIterator[object]:
    """Yield one store per adapter."""
    store = await open_store(request.param, DSN)
    yield store
    if hasattr(store, "close"):
        await store.close()


async def _entries_of(store, payment_id: str) -> list[tuple[str, Direction, int]]:
    """Entries of one payment, as comparable tuples."""
    return [
        (e.account_id, e.direction, e.amount_cents)
        for e in await store.entries()
        if e.transaction_id.startswith(payment_id)
    ]


async def test_pending_then_authorized(store):
    """A payment is created PENDING and moves to AUTHORIZED with its bank reference."""
    payment = _payment()
    assert (await store.create_pending(payment)).state is PaymentState.PENDING

    view = await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "hold_1", []
    )

    assert view.state is PaymentState.AUTHORIZED
    assert (await store.get_payment(payment.payment_id)).provider_reference == "hold_1"


async def test_invalid_transition_leaves_ledger_unchanged(store):
    """A refused transition writes neither the state nor the entries."""
    payment = _payment()
    await store.create_pending(payment)

    with pytest.raises(InvalidTransitionError):
        await store.transition(payment.payment_id, PaymentState.CAPTURED, "K2", None, _postings())

    assert (await store.get_payment(payment.payment_id)).state is PaymentState.PENDING
    assert await _entries_of(store, payment.payment_id) == []


async def test_unbalanced_postings_rejected_nothing_written(store):
    """Debits differ from credits: the state does not change and nothing is posted."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(payment.payment_id, PaymentState.AUTHORIZED, "K1", "hold_1", [])

    with pytest.raises(UnbalancedTransactionError):
        await store.transition(
            payment.payment_id, PaymentState.CAPTURED, "K2", None, _postings(credit=3_999)
        )

    assert (await store.get_payment(payment.payment_id)).state is PaymentState.AUTHORIZED
    assert await _entries_of(store, payment.payment_id) == []


async def test_captured_posts_two_entries_in_order(store):
    """A capture appends the debit and then the credit, in log order."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(payment.payment_id, PaymentState.AUTHORIZED, "K1", "hold_1", [])

    await store.transition(payment.payment_id, PaymentState.CAPTURED, "K2", None, _postings())

    assert await _entries_of(store, payment.payment_id) == [
        ("clearing:bank", Direction.DEBIT, 4_000),
        ("merchant:rides", Direction.CREDIT, 4_000),
    ]


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.postgres
@pytest.mark.skipif(DSN is None, reason="LEDGER_DSN not set")
async def test_update_entries_refused(store):
    """The database itself refuses to edit or delete a posted entry."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(payment.payment_id, PaymentState.AUTHORIZED, "K1", "hold_1", [])
    await store.transition(payment.payment_id, PaymentState.CAPTURED, "K2", None, _postings())

    conn = await asyncpg.connect(DSN)
    try:
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await conn.execute("UPDATE entries SET amount_cents = 1")
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await conn.execute("DELETE FROM entries")
    finally:
        await conn.close()


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.postgres
@pytest.mark.skipif(DSN is None, reason="LEDGER_DSN not set")
async def test_unbalanced_sql_insert_refused_at_commit(store):
    """A lone debit inserted by hand is refused when the transaction commits."""
    tx = f"manual_{uuid.uuid4().hex}"
    conn = await asyncpg.connect(DSN)
    try:
        with pytest.raises(asyncpg.RaiseError, match="unbalanced"):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO entries (transaction_id, account_id, direction, amount_cents)"
                    " VALUES ($1, 'clearing:bank', 'debit', 100)",
                    tx,
                )
        assert await conn.fetchval("SELECT count(*) FROM entries WHERE transaction_id=$1", tx) == 0
    finally:
        await conn.close()


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.postgres
@pytest.mark.skipif(DSN is None, reason="LEDGER_DSN not set")
async def test_state_survives_reconnect(store):
    """The ledger restarts between authorize and capture: the capture still works."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(payment.payment_id, PaymentState.AUTHORIZED, "K1", "hold_1", [])
    await store.close()

    reopened = await open_store("postgres", DSN)
    try:
        view = await reopened.transition(
            payment.payment_id, PaymentState.CAPTURED, "K2", None, _postings()
        )
        assert view.state is PaymentState.CAPTURED
    finally:
        await reopened.close()
    store.close = _noop  # already closed above


async def _noop() -> None:
    """Stand-in for a close already done."""
