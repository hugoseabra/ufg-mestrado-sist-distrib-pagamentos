"""In-memory ledger store.

Holds the same data the PostgreSQL schema will hold (payments, entries,
idempotency keys) and enforces the same rules, so the service code above it
does not change when the adapter does.
"""

from paycore.contracts import Direction, Entry, NewPayment, PaymentView, Posting
from paycore.errors import NotFoundError, UnbalancedTransactionError
from paycore.states import PaymentState, assert_transition


class InMemoryLedgerStore:
    """Append-only ledger kept in process memory."""

    def __init__(self) -> None:
        """Start with an empty ledger."""
        self._entries: list[Entry] = []
        self._payments: dict[str, PaymentView] = {}
        self._transaction_by_key: dict[str, str] = {}

    def post_transaction(self, transaction_id: str, postings: list[Posting]) -> list[Entry]:
        """Append one balanced transaction and return the entries written.

        Raises:
            UnbalancedTransactionError: debits and credits differ; nothing is written.
        """
        debits = sum(p.amount_cents for p in postings if p.direction is Direction.DEBIT)
        credits = sum(p.amount_cents for p in postings if p.direction is Direction.CREDIT)
        if debits != credits:
            raise UnbalancedTransactionError(f"debits {debits} != credits {credits}")
        first_seq = len(self._entries) + 1
        written = [
            Entry(seq=first_seq + offset, transaction_id=transaction_id, **posting.model_dump())
            for offset, posting in enumerate(postings)
        ]
        self._entries.extend(written)
        return written

    async def entries(self) -> list[Entry]:
        """Return every entry, in log order."""
        return list(self._entries)

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        view = PaymentView(state=PaymentState.PENDING, **payment.model_dump())
        self._payments[payment.payment_id] = view
        self._transaction_by_key[payment.idempotency_key] = payment.payment_id
        return view

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return a payment or raise :class:`NotFoundError`."""
        try:
            return self._payments[payment_id]
        except KeyError:
            raise NotFoundError(payment_id) from None

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None,
        postings: list[Posting],
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit.

        The state change, the entries and the idempotency key are applied
        together: a refused transition or an unbalanced transaction leaves the
        ledger exactly as it was.
        """
        current = await self.get_payment(payment_id)
        assert_transition(current.state, target)
        transaction_id = f"{payment_id}:{target}"
        if postings:
            self.post_transaction(transaction_id, postings)
        self._transaction_by_key[idempotency_key] = transaction_id
        updated = current.model_copy(
            update={
                "state": target,
                "provider_reference": provider_reference or current.provider_reference,
            }
        )
        self._payments[payment_id] = updated
        return updated

    async def transactions_by_key(self) -> dict[str, str]:
        """Return the transaction recorded for each idempotency key."""
        return dict(self._transaction_by_key)

    async def payments(self) -> list[PaymentView]:
        """Return every payment."""
        return list(self._payments.values())
