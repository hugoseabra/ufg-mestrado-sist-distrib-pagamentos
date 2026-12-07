"""Storage port of the ledger service.

The HTTP layer depends only on this protocol; the profile picks memory or
PostgreSQL behind it.
"""

from typing import Protocol

from paycore.contracts import (
    CaptureRecord,
    DayClose,
    Entry,
    NewPayment,
    PaymentView,
    Posting,
    StuckPayment,
)
from paycore.events import OutboxEvent
from paycore.states import PaymentState


class LedgerStore(Protocol):
    """Everything the ledger service stores, with the same rules in every adapter."""

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        ...

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return a payment or raise ``NotFoundError``."""
        ...

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None,
        postings: list[Posting],
        request_hash: str | None = None,
        amount_cents: int | None = None,
        hold_expires_at: float | None = None,
        fences: dict[str, int] | None = None,
        client_time: float | None = None,
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        ...

    async def entries(self) -> list[Entry]:
        """Return every entry, in log order."""
        ...

    async def transactions_by_key(self) -> dict[str, str]:
        """Return the transaction recorded for each idempotency key."""
        ...

    async def payments(self) -> list[PaymentView]:
        """Return every payment."""
        ...

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        ...

    async def authorized(self, older_than_s: float) -> list[PaymentView]:
        """Return AUTHORIZED payments untouched for more than ``older_than_s``."""
        ...

    async def pending_events(self, limit: int = 100) -> list[OutboxEvent]:
        """Events written to the outbox and not yet published, in log order."""
        ...

    async def mark_published(self, seqs: list[int]) -> None:
        """Record that the events with ``seqs`` reached the bus."""
        ...

    async def last_seq(self) -> int:
        """Position of the newest event in the log."""
        ...

    async def post_transfer(
        self,
        idempotency_key: str,
        transaction_id: str,
        postings: list[Posting],
        fences: dict[str, int] | None = None,
        funded_account: str | None = None,
        event: OutboxEvent | None = None,
    ) -> str:
        """Post a transaction outside any payment, once per key; return its id."""
        ...

    async def balance(self, account_id: str) -> int:
        """Credits minus debits of one account, read from the primary."""
        ...

    async def close_day(self, day: str) -> DayClose:
        """Cut the log: the day holds the entries up to the newest one now (D16)."""
        ...

    async def captures(self, from_seq: int, to_seq: int) -> list[CaptureRecord]:
        """Captures whose entries lie between two positions of the log."""
        ...
