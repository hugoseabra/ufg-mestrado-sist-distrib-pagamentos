"""HTTP adapters behind the ports of the payment service."""

import httpx

from paycore.contracts import NewPayment, PaymentView, Posting, ProviderResult, TransitionRequest
from paycore.states import PaymentState


class HttpLedger:
    """LedgerPort adapter that calls the ledger service over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the ledger service."""
        self._client = client

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        response = await self._client.post("/payments", json=payment.model_dump())
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        response = await self._client.get(f"/payments/{payment_id}")
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None = None,
        postings: list[Posting] | None = None,
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        request = TransitionRequest(
            target=target,
            idempotency_key=idempotency_key,
            provider_reference=provider_reference,
            postings=postings or [],
        )
        response = await self._client.post(
            f"/payments/{payment_id}/transitions", json=request.model_dump()
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())


class HttpBankProvider:
    """ProviderPort adapter that calls the issuing bank over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the bank."""
        self._client = client

    async def authorize(self, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve an amount without debiting it."""
        response = await self._client.post(
            "/bank/authorizations", json={"card_token": card_token, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def capture(self, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Debit an amount from an existing hold."""
        response = await self._client.post(
            "/bank/captures", json={"hold_id": hold_reference, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())
