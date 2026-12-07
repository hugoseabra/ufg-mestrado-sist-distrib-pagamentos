"""Unit tests for the double-entry rule of the ledger store."""

import pytest

from ledger.store import InMemoryLedgerStore
from paycore.contracts import Direction, Posting
from paycore.errors import UnbalancedTransactionError

pytestmark = pytest.mark.anyio


async def test_balanced_transaction_is_appended_in_sequence():
    """Debits equal credits: both entries are written with growing seq numbers."""
    store = InMemoryLedgerStore()

    entries = store.post_transaction(
        "tx-1",
        [
            Posting(account_id="clearing:bank", direction=Direction.DEBIT, amount_cents=4000),
            Posting(account_id="merchant:rides", direction=Direction.CREDIT, amount_cents=4000),
        ],
    )

    assert [entry.seq for entry in entries] == [1, 2]
    assert await store.entries() == entries


async def test_unbalanced_transaction_is_rejected_and_writes_nothing():
    """Debits differ from credits: the whole transaction is refused."""
    store = InMemoryLedgerStore()

    with pytest.raises(UnbalancedTransactionError):
        store.post_transaction(
            "tx-1",
            [
                Posting(account_id="clearing:bank", direction=Direction.DEBIT, amount_cents=4000),
                Posting(account_id="merchant:rides", direction=Direction.CREDIT, amount_cents=3999),
            ],
        )

    assert await store.entries() == []
