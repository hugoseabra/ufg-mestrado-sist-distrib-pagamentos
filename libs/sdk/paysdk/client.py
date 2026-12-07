"""Client SDK used by the ride application.

Tokenizes the card, creates one idempotency key per operation and talks to the
gateway. The card number never reaches the platform, only its token.
"""

import uuid

import httpx

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER, PaymentView


class PaymentsClient:
    """Thin client over the gateway API."""

    def __init__(self, gateway: httpx.AsyncClient, vault: httpx.AsyncClient, api_key: str) -> None:
        """Receive the clients that reach the gateway and the token vault."""
        self._gateway = gateway
        self._vault = vault
        self._api_key = api_key

    @staticmethod
    def new_key() -> str:
        """Create the idempotency key of one operation."""
        return uuid.uuid4().hex

    async def tokenize(self, card_number: str) -> str:
        """Exchange a card number for a token at the vault."""
        response = await self._vault.post("/vault/tokens", json={"card_number": card_number})
        response.raise_for_status()
        return response.json()["card_token"]

    async def authorize(
        self, merchant_id: str, card_token: str, amount_cents: int, key: str | None = None
    ) -> PaymentView:
        """Ask the platform to reserve an amount on the card."""
        response = await self._gateway.post(
            "/payments",
            headers=self._headers(key),
            json={
                "merchant_id": merchant_id,
                "card_token": card_token,
                "amount_cents": amount_cents,
            },
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def capture(
        self, payment_id: str, amount_cents: int, key: str | None = None
    ) -> PaymentView:
        """Ask the platform to debit an amount previously reserved."""
        response = await self._gateway.post(
            f"/payments/{payment_id}/capture",
            headers=self._headers(key),
            json={"amount_cents": amount_cents},
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    def _headers(self, key: str | None) -> dict[str, str]:
        """Build the headers of a request that moves money."""
        return {API_KEY_HEADER: self._api_key, IDEMPOTENCY_HEADER: key or self.new_key()}
