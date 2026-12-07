"""One adapter per external provider, behind a single interface (D14).

Card acquirers answer at once. Transfer providers (a local payment method)
accept now and confirm later by a signed notice. Each adapter normalizes the
answer to approved, declined or pending, and tells apart the two kinds of
failure: *unavailable* (nothing was done, another provider may be tried) and
*no answer in time* (it may have been done: never route elsewhere).
"""

import asyncio

import httpx

from paycore.contracts import IDEMPOTENCY_HEADER, ProviderResult


class ProviderUnavailableError(Exception):
    """The provider refused the connection or said it is down: nothing was done."""


class ProviderClient:
    """Adapter of one provider at the simulator (or, on AWS, at its real endpoint)."""

    def __init__(
        self, name: str, kind: str, client: httpx.AsyncClient, timeout_s: float = 2.0
    ) -> None:
        """``kind`` is ``card`` or ``transfer``."""
        self.name = name
        self.kind = kind
        self._client = client
        self._timeout_s = timeout_s

    async def _call(
        self, method: str, path: str, key: str | None = None, body: dict | None = None
    ) -> httpx.Response:
        """One call with a deadline; classify the failure."""
        headers = {IDEMPOTENCY_HEADER: key} if key else {}
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.request(
                    method, f"/{self.name}{path}", headers=headers, json=body
                )
        except TimeoutError as error:
            raise httpx.ReadTimeout(f"{self.name} gave no answer in time") from error
        except httpx.ConnectError as error:
            raise ProviderUnavailableError(self.name) from error
        if response.status_code == 503:
            raise ProviderUnavailableError(self.name)
        return response

    async def authorize(self, key: str, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve (card) or request (transfer) an amount; a transfer answers ``pending``."""
        path = "/authorizations" if self.kind == "card" else "/payments"
        response = await self._call(
            "POST", path, key, {"card_token": card_token, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def capture(self, key: str, reference: str, amount_cents: int) -> ProviderResult:
        """Debit the hold; a settled transfer has nothing left to capture."""
        if self.kind == "transfer":
            return ProviderResult(approved=True, reference=reference)
        response = await self._call(
            "POST", "/captures", key, {"hold_id": reference, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def release(self, key: str, reference: str) -> ProviderResult:
        """Cancel the hold."""
        if self.kind == "transfer":
            return ProviderResult(approved=False, reference=reference, reason="not_supported")
        response = await self._call("POST", "/releases", key, {"hold_id": reference})
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def refund(self, key: str, reference: str, amount_cents: int) -> ProviderResult:
        """Give money back."""
        if self.kind == "transfer":
            return ProviderResult(approved=False, reference=reference, reason="not_supported")
        response = await self._call(
            "POST", "/refunds", key, {"hold_id": reference, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def hold_status(self, reference: str) -> str:
        """The provider's status of a hold; a transfer never expires."""
        if self.kind == "transfer":
            return "ACTIVE"
        response = await self._call("GET", f"/holds/{reference}")
        response.raise_for_status()
        return response.json()["status"]

    async def lookup(self, key: str) -> ProviderResult | None:
        """What ``key`` produced here; ``None`` if this provider never received it."""
        response = await self._call("GET", f"/operations/{key}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())
