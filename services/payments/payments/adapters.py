"""HTTP adapters behind the ports of the payment service."""

import httpx

from paycore.contracts import (
    IDEMPOTENCY_HEADER,
    NewPayment,
    PaymentView,
    Posting,
    ProviderResult,
    StuckPayment,
    TransitionRequest,
)
from paycore.errors import (
    IdempotencyConflictError,
    InvalidTransitionError,
    NotFoundError,
    UnbalancedTransactionError,
)
from paycore.states import PaymentState

_CONFLICTS = {
    "idempotency_conflict": IdempotencyConflictError,
    "invalid_transition": InvalidTransitionError,
    "unbalanced_transaction": UnbalancedTransactionError,
}


def _raise_domain_error(response: httpx.Response) -> None:
    """Turn the ledger's HTTP errors back into domain errors."""
    if response.status_code == 404:
        raise NotFoundError(response.json().get("detail", "not found"))
    if response.status_code == 409:
        detail = response.json().get("detail", {})
        error = _CONFLICTS.get(detail.get("code"), InvalidTransitionError)
        raise error(detail.get("message", "conflict"))
    response.raise_for_status()


class HttpLedger:
    """LedgerPort adapter that calls the ledger service over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the ledger service."""
        self._client = client

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        response = await self._client.post("/payments", json=payment.model_dump())
        _raise_domain_error(response)
        return PaymentView.model_validate(response.json())

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        response = await self._client.get(f"/payments/{payment_id}")
        _raise_domain_error(response)
        return PaymentView.model_validate(response.json())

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
        request = TransitionRequest(
            target=target,
            idempotency_key=idempotency_key,
            provider_reference=provider_reference,
            postings=postings or [],
            request_hash=request_hash,
        )
        response = await self._client.post(
            f"/payments/{payment_id}/transitions", json=request.model_dump()
        )
        _raise_domain_error(response)
        return PaymentView.model_validate(response.json())

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        response = await self._client.get("/payments/stuck", params={"older_than_s": older_than_s})
        _raise_domain_error(response)
        return [StuckPayment.model_validate(item) for item in response.json()]


class HttpBankProvider:
    """ProviderPort adapter that calls the issuing bank over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the bank."""
        self._client = client

    async def authorize(self, key: str, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve an amount without debiting it; repeating ``key`` never reserves twice."""
        response = await self._client.post(
            "/bank/authorizations",
            headers={IDEMPOTENCY_HEADER: key},
            json={"card_token": card_token, "amount_cents": amount_cents},
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def capture(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Debit an amount from an existing hold; repeating ``key`` never debits twice."""
        response = await self._client.post(
            "/bank/captures",
            headers={IDEMPOTENCY_HEADER: key},
            json={"hold_id": hold_reference, "amount_cents": amount_cents},
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def lookup(self, key: str) -> ProviderResult | None:
        """Ask the bank what ``key`` produced; ``None`` if it never received it."""
        response = await self._client.get(f"/bank/operations/{key}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())
