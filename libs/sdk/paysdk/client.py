"""Client SDK used by the ride application.

Tokenizes the card, creates one idempotency key per operation and talks to the
gateway. The card number never reaches the platform, only its token.
"""

import asyncio
import random
import uuid

import httpx

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER, PaymentView


class PaymentsClient:
    """Thin client over the gateway API."""

    def __init__(
        self,
        gateway: httpx.AsyncClient,
        vault: httpx.AsyncClient,
        api_key: str,
        retries: int = 3,
        backoff_s: float = 0.05,
    ) -> None:
        """Receive the clients that reach the gateway and the token vault.

        ``retries`` resends after a lost reply (transport error or 5xx), always
        with the same key, waiting ``backoff_s`` doubled each time plus jitter.
        """
        self._gateway = gateway
        self._vault = vault
        self._api_key = api_key
        self._retries = retries
        self._backoff_s = backoff_s
        self.attempts = 0

    async def _send(self, path: str, key: str, body: dict[str, object]) -> httpx.Response:
        """POST that moves money, resent with the same key while no answer arrives."""
        headers = self._headers(key)
        delay = self._backoff_s
        self.attempts = 0
        while True:
            self.attempts += 1
            try:
                response = await self._gateway.post(path, headers=headers, json=body)
                if response.status_code < 500 or self.attempts > self._retries:
                    return response
            except httpx.TransportError:
                if self.attempts > self._retries:
                    raise
            await asyncio.sleep(delay + random.uniform(0, delay))
            delay *= 2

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
        response = await self._send(
            "/payments",
            key or self.new_key(),
            {"merchant_id": merchant_id, "card_token": card_token, "amount_cents": amount_cents},
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def capture(
        self, payment_id: str, amount_cents: int, key: str | None = None
    ) -> PaymentView:
        """Ask the platform to debit an amount previously reserved."""
        response = await self._send(
            f"/payments/{payment_id}/capture", key or self.new_key(), {"amount_cents": amount_cents}
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def release(self, payment_id: str, key: str | None = None) -> PaymentView:
        """Ask the platform to cancel a reservation."""
        response = await self._send(f"/payments/{payment_id}/release", key or self.new_key(), {})
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def refund(
        self, payment_id: str, amount_cents: int, key: str | None = None
    ) -> PaymentView:
        """Ask the platform to give back part or all of a captured amount."""
        response = await self._send(
            f"/payments/{payment_id}/refund", key or self.new_key(), {"amount_cents": amount_cents}
        )
        response.raise_for_status()
        return PaymentView.model_validate(response.json())

    async def payout(self, merchant_id: str, amount_cents: int, key: str | None = None) -> str:
        """Ask the platform to transfer part of a merchant's balance; returns the transaction."""
        response = await self._send(
            "/payouts",
            key or self.new_key(),
            {"merchant_id": merchant_id, "amount_cents": amount_cents},
        )
        response.raise_for_status()
        return response.json()["transaction_id"]

    def _headers(self, key: str | None) -> dict[str, str]:
        """Build the headers of a request that moves money."""
        return {API_KEY_HEADER: self._api_key, IDEMPOTENCY_HEADER: key or self.new_key()}
