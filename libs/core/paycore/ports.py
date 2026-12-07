"""Ports: the interfaces a service depends on.

A service knows only these protocols; the deployment profile chooses the
adapter behind each one (policy separated from mechanism).
"""

from typing import Protocol

from paycore.contracts import (
    CaptureRecord,
    DayClose,
    NewPayment,
    PaymentView,
    Posting,
    ProviderResult,
    StuckPayment,
)
from paycore.events import OutboxEvent
from paycore.states import PaymentState


class LedgerPort(Protocol):
    """What the payment service needs from the ledger."""

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        ...

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        ...

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None = None,
        postings: list[Posting] | None = None,
        request_hash: str | None = None,
        amount_cents: int | None = None,
        hold_expires_at: float | None = None,
        fences: dict[str, int] | None = None,
        client_time: float | None = None,
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        ...

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        ...

    async def authorized(self, older_than_s: float) -> list[PaymentView]:
        """Return AUTHORIZED payments untouched for more than ``older_than_s``."""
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


class ProviderPort(Protocol):
    """What the payment service needs from an external payment provider."""

    async def authorize(
        self, key: str, card_token: str, amount_cents: int, method: str = "card"
    ) -> ProviderResult:
        """Reserve an amount without debiting it; repeating ``key`` never reserves twice.

        A provider that confirms later answers ``reason="pending"``.
        """
        ...

    async def capture(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Debit an amount from an existing hold; repeating ``key`` never debits twice."""
        ...

    async def release(self, key: str, hold_reference: str) -> ProviderResult:
        """Cancel a hold; repeating ``key`` never releases twice."""
        ...

    async def refund(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Give back up to the captured amount; repeating ``key`` never refunds twice."""
        ...

    async def hold_status(self, hold_reference: str) -> str:
        """The provider's status of a hold: ACTIVE, CAPTURED, RELEASED or EXPIRED."""
        ...

    async def fx_rate(self, pair: str) -> int:
        """Current exchange rate of ``pair``, in millionths."""
        ...

    async def lookup(self, key: str) -> ProviderResult | None:
        """Ask what the operation sent with ``key`` produced; ``None`` if never received."""
        ...
