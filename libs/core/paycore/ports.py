"""Ports: the interfaces a service depends on.

A service knows only these protocols; the deployment profile chooses the
adapter behind each one (policy separated from mechanism).
"""

from typing import Protocol

from paycore.contracts import NewPayment, PaymentView, Posting, ProviderResult, StuckPayment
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
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        ...

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        ...


class ProviderPort(Protocol):
    """What the payment service needs from an external payment provider."""

    async def authorize(self, key: str, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve an amount without debiting it; repeating ``key`` never reserves twice."""
        ...

    async def capture(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Debit an amount from an existing hold; repeating ``key`` never debits twice."""
        ...

    async def lookup(self, key: str) -> ProviderResult | None:
        """Ask what the operation sent with ``key`` produced; ``None`` if never received."""
        ...
