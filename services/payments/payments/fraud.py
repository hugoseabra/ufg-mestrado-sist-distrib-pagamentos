"""The payment service's view of the antifraud: a call with a deadline and a failure policy.

If the antifraud does not answer in time the payment is not stuck waiting:
the configured policy decides (D3). Small amounts are approved ("fail open"),
large ones declined ("fail closed"); the limit is configuration.
"""

import asyncio

import httpx
from pydantic import BaseModel


class FraudVerdict(BaseModel):
    """Approve or decline, with the reason."""

    approved: bool
    reason: str | None = None


class HttpFraud:
    """Calls the antifraud service, applying the failure policy on timeout or error."""

    def __init__(
        self, client: httpx.AsyncClient, timeout_s: float = 0.3, fail_open_max_cents: int = 10_000
    ) -> None:
        """Keep the client, the deadline and the largest amount approved without an answer."""
        self._client = client
        self._timeout_s = timeout_s
        self._fail_open_max_cents = fail_open_max_cents

    async def check(self, card_token: str, merchant_id: str, amount_cents: int) -> FraudVerdict:
        """Ask the antifraud; on silence, apply the policy."""
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.post(
                    "/check",
                    json={
                        "card_token": card_token,
                        "merchant_id": merchant_id,
                        "amount_cents": amount_cents,
                    },
                )
            response.raise_for_status()
            return FraudVerdict.model_validate(response.json())
        except (TimeoutError, httpx.HTTPError):
            if amount_cents <= self._fail_open_max_cents:
                return FraudVerdict(approved=True, reason="antifraud_unavailable_fail_open")
            return FraudVerdict(approved=False, reason="antifraud_unavailable_fail_closed")
