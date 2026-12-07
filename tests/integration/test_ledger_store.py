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
from paycore.errors import (
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidTransitionError,
    NotFoundError,
    StaleLockError,
    UnbalancedTransactionError,
)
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
        request_hash="h4000",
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
        await store.transition(
            payment.payment_id, PaymentState.CAPTURED, f"K2_{payment.payment_id}", None, _postings()
        )

    assert (await store.get_payment(payment.payment_id)).state is PaymentState.PENDING
    assert await _entries_of(store, payment.payment_id) == []


async def test_unbalanced_postings_rejected_nothing_written(store):
    """Debits differ from credits: the state does not change and nothing is posted."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "hold_1", []
    )

    with pytest.raises(UnbalancedTransactionError):
        await store.transition(
            payment.payment_id,
            PaymentState.CAPTURED,
            f"K2_{payment.payment_id}",
            None,
            _postings(credit=3_999),
        )

    assert (await store.get_payment(payment.payment_id)).state is PaymentState.AUTHORIZED
    assert await _entries_of(store, payment.payment_id) == []


async def test_captured_posts_two_entries_in_order(store):
    """A capture appends the debit and then the credit, in log order."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "hold_1", []
    )

    await store.transition(
        payment.payment_id, PaymentState.CAPTURED, f"K2_{payment.payment_id}", None, _postings()
    )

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
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "hold_1", []
    )
    await store.transition(
        payment.payment_id, PaymentState.CAPTURED, f"K2_{payment.payment_id}", None, _postings()
    )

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
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "hold_1", []
    )
    await store.close()

    reopened = await open_store("postgres", DSN)
    try:
        view = await reopened.transition(
            payment.payment_id, PaymentState.CAPTURED, f"K2_{payment.payment_id}", None, _postings()
        )
        assert view.state is PaymentState.CAPTURED
    finally:
        await reopened.close()
    store.close = _noop  # already closed above


async def _noop() -> None:
    """Stand-in for a close already done."""


def _same(payment: NewPayment, **changes) -> NewPayment:
    """The same request again, optionally with some fields changed."""
    return payment.model_copy(update=changes)


async def test_same_key_same_request_returns_existing(store):
    """A repeated creation with its key returns the payment already recorded."""
    payment = _payment()
    first = await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "h", []
    )

    again = await store.create_pending(_same(payment))

    assert again.payment_id == first.payment_id
    assert again.state is PaymentState.AUTHORIZED


async def test_same_key_different_request_conflicts(store):
    """The same key with a different body is refused; nothing is created."""
    payment = _payment()
    await store.create_pending(payment)

    with pytest.raises(IdempotencyConflictError):
        await store.create_pending(
            _same(payment, payment_id="pay_other", amount_cents=9_999, request_hash="other")
        )

    with pytest.raises(NotFoundError):
        await store.get_payment("pay_other")


async def test_repeated_transition_with_same_key_posts_once(store):
    """A capture repeated with its key returns the stored state and posts nothing new."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "h", []
    )
    key = f"K2_{payment.payment_id}"

    first = await store.transition(
        payment.payment_id, PaymentState.CAPTURED, key, None, _postings()
    )
    again = await store.transition(
        payment.payment_id, PaymentState.CAPTURED, key, None, _postings()
    )

    assert first == again
    assert len(await _entries_of(store, payment.payment_id)) == 2


async def test_second_capture_with_another_key_refused(store):
    """A payment already captured refuses a capture that carries a new key."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "h", []
    )
    await store.transition(
        payment.payment_id, PaymentState.CAPTURED, f"K2_{payment.payment_id}", None, _postings()
    )

    with pytest.raises(InvalidTransitionError):
        await store.transition(
            payment.payment_id, PaymentState.CAPTURED, f"K3_{payment.payment_id}", None, _postings()
        )

    assert len(await _entries_of(store, payment.payment_id)) == 2


async def test_authorize_key_cannot_be_reused_to_capture(store):
    """A key belongs to one operation: the authorization key cannot capture."""
    payment = _payment()
    await store.create_pending(payment)
    await store.transition(
        payment.payment_id, PaymentState.AUTHORIZED, payment.idempotency_key, "h", []
    )

    with pytest.raises(IdempotencyConflictError):
        await store.transition(
            payment.payment_id, PaymentState.CAPTURED, payment.idempotency_key, None, _postings()
        )


async def test_stuck_lists_old_pending_and_unknown(store):
    """The resolver's query: PENDING and UNKNOWN payments older than a threshold."""
    pending, unknown, done = _payment(), _payment(), _payment()
    for p in (pending, unknown, done):
        await store.create_pending(p)
    await store.transition(
        unknown.payment_id, PaymentState.UNKNOWN, unknown.idempotency_key, None, []
    )
    await store.transition(done.payment_id, PaymentState.AUTHORIZED, done.idempotency_key, "h", [])

    stuck = {s.payment_id: s.idempotency_key for s in await store.stuck(older_than_s=0)}

    assert stuck[pending.payment_id] == pending.idempotency_key
    assert stuck[unknown.payment_id] == unknown.idempotency_key
    assert done.payment_id not in stuck
    assert pending.payment_id not in {s.payment_id for s in await store.stuck(older_than_s=3600)}


async def test_amounts_follow_the_transitions(store):
    """Hold validity on AUTHORIZED, captured amount on CAPTURED, refunded on REFUNDED."""
    payment = _payment()
    await store.create_pending(payment)
    pid = payment.payment_id
    await store.transition(
        pid, PaymentState.AUTHORIZED, payment.idempotency_key, "h", [], hold_expires_at=1e9
    )
    await store.transition(
        pid, PaymentState.CAPTURED, f"K2_{pid}", None, _postings(3_200, 3_200), amount_cents=3_200
    )
    refund = [
        Posting(account_id="merchant:rides", direction=Direction.DEBIT, amount_cents=3_200),
        Posting(account_id="clearing:bank", direction=Direction.CREDIT, amount_cents=3_200),
    ]
    view = await store.transition(
        pid, PaymentState.REFUNDED, f"K3_{pid}", None, refund, amount_cents=3_200
    )

    assert (view.hold_expires_at, view.captured_cents, view.refunded_cents) == (1e9, 3_200, 3_200)
    assert [p.payment_id for p in await store.authorized(older_than_s=0)].count(pid) == 0


async def test_outbox_written_with_each_change(store):
    """Every transition writes its event in the same unit; marking it published removes it."""
    payment = _payment()
    await store.create_pending(payment)
    pid = payment.payment_id
    await store.transition(pid, PaymentState.AUTHORIZED, payment.idempotency_key, "h", [])

    mine = [e for e in await store.pending_events(1_000_000) if e.payment_id == pid]
    assert [e.event_id for e in mine] == [f"{pid}:AUTHORIZED"]
    assert mine[0].seq <= await store.last_seq()

    await store.mark_published([mine[0].seq])
    assert pid not in {e.payment_id for e in await store.pending_events(1_000_000)}


async def test_stale_lock_token_is_refused(store):
    """A posting with a token older than the account's last one is refused (D8)."""
    merchant = f"merchant:{uuid.uuid4().hex}"
    pay_in = [
        Posting(account_id="clearing:bank", direction=Direction.DEBIT, amount_cents=4_000),
        Posting(account_id=merchant, direction=Direction.CREDIT, amount_cents=4_000),
    ]
    await store.post_transfer(f"T1-{merchant}", f"t1-{merchant}", pay_in, fences={merchant: 10})

    with pytest.raises(StaleLockError):
        await store.post_transfer(f"T2-{merchant}", f"t2-{merchant}", pay_in, fences={merchant: 9})

    assert await store.balance(merchant) == 4_000


async def test_transfer_is_idempotent_and_checks_funds(store):
    """A payout debits a funded account once per key; never below zero."""
    merchant = f"merchant:{uuid.uuid4().hex}"
    pay_in = [
        Posting(account_id="clearing:bank", direction=Direction.DEBIT, amount_cents=4_000),
        Posting(account_id=merchant, direction=Direction.CREDIT, amount_cents=4_000),
    ]
    payout = [
        Posting(account_id=merchant, direction=Direction.DEBIT, amount_cents=4_000),
        Posting(account_id="payouts:bank", direction=Direction.CREDIT, amount_cents=4_000),
    ]
    await store.post_transfer(f"IN-{merchant}", f"in-{merchant}", pay_in)

    first = await store.post_transfer(
        f"P1-{merchant}", f"p1-{merchant}", payout, funded_account=merchant
    )
    again = await store.post_transfer(
        f"P1-{merchant}", f"p1-{merchant}", payout, funded_account=merchant
    )
    with pytest.raises(InsufficientFundsError):
        await store.post_transfer(
            f"P2-{merchant}", f"p2-{merchant}", payout, funded_account=merchant
        )

    assert first == again
    assert await store.balance(merchant) == 0


async def test_day_close_is_a_cut_of_the_log(store):
    """Closing a day records a range of seq; closing it again returns the same range."""
    payment = _payment()
    pid = payment.payment_id
    await store.create_pending(payment)
    await store.transition(pid, PaymentState.AUTHORIZED, payment.idempotency_key, "h", [])
    await store.transition(
        pid, PaymentState.CAPTURED, f"K2_{pid}", None, _postings(), amount_cents=4_000
    )
    day = f"day-{pid}"

    cut = await store.close_day(day)
    again = await store.close_day(day)

    assert cut == again and cut.from_seq <= cut.to_seq
    captured = [c for c in await store.captures(cut.from_seq, cut.to_seq) if c.payment_id == pid]
    assert [(c.key, c.amount_cents) for c in captured] == [(f"K2_{pid}", 4_000)]
