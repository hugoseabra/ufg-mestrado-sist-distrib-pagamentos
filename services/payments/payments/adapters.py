"""HTTP adapters behind the ports of the payment service."""

import asyncio

import httpx

from paycore.contracts import (
    IDEMPOTENCY_HEADER,
    CaptureRecord,
    DayClose,
    NewPayment,
    PaymentView,
    Posting,
    ProviderResult,
    StuckPayment,
    TransferRequest,
    TransitionRequest,
)
from paycore.errors import (
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidTransitionError,
    LedgerUnavailableError,
    NotFoundError,
    StaleLockError,
    UnbalancedTransactionError,
)
from paycore.events import OutboxEvent
from paycore.states import PaymentState

_CONFLICTS = {
    "idempotency_conflict": IdempotencyConflictError,
    "invalid_transition": InvalidTransitionError,
    "unbalanced_transaction": UnbalancedTransactionError,
    "stale_lock": StaleLockError,
    "insufficient_funds": InsufficientFundsError,
}


def _raise_domain_error(response: httpx.Response) -> None:
    """Turn the ledger's HTTP errors back into domain errors."""
    if response.status_code == 404:
        raise NotFoundError(response.json().get("detail", "not found"))
    if response.status_code == 503:
        raise LedgerUnavailableError(response.json().get("detail", "ledger unavailable"))
    if response.status_code == 409:
        detail = response.json().get("detail", {})
        error = _CONFLICTS.get(detail.get("code"), InvalidTransitionError)
        raise error(detail.get("message", "conflict"))
    response.raise_for_status()


class _LedgerClient:
    """The ledger's HTTP client: no answer means "ledger unavailable", never a crash."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def get(self, *args, **kwargs) -> httpx.Response:
        try:
            return await self._client.get(*args, **kwargs)
        except httpx.TransportError as error:
            raise LedgerUnavailableError(f"ledger did not answer: {error!r}") from error

    async def post(self, *args, **kwargs) -> httpx.Response:
        try:
            return await self._client.post(*args, **kwargs)
        except httpx.TransportError as error:
            raise LedgerUnavailableError(f"ledger did not answer: {error!r}") from error


class HttpLedger:
    """LedgerPort adapter that calls the ledger service over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the ledger service."""
        self._client = _LedgerClient(client)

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
        amount_cents: int | None = None,
        hold_expires_at: float | None = None,
        fences: dict[str, int] | None = None,
        client_time: float | None = None,
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        request = TransitionRequest(
            target=target,
            idempotency_key=idempotency_key,
            provider_reference=provider_reference,
            postings=postings or [],
            request_hash=request_hash,
            amount_cents=amount_cents,
            hold_expires_at=hold_expires_at,
            fences=fences,
            client_time=client_time,
        )
        response = await self._client.post(
            f"/payments/{payment_id}/transitions", json=request.model_dump()
        )
        _raise_domain_error(response)
        return PaymentView.model_validate(response.json())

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
        request = TransferRequest(
            idempotency_key=idempotency_key,
            transaction_id=transaction_id,
            postings=postings,
            fences=fences,
            funded_account=funded_account,
            event=event,
        )
        response = await self._client.post("/transfers", json=request.model_dump())
        _raise_domain_error(response)
        return response.json()["transaction_id"]

    async def balance(self, account_id: str) -> int:
        """Credits minus debits of one account."""
        response = await self._client.get(f"/accounts/{account_id}/balance")
        _raise_domain_error(response)
        return response.json()["balance_cents"]

    async def close_day(self, day: str) -> DayClose:
        """Cut the day at the current position of the log (D16)."""
        response = await self._client.post(f"/days/{day}/close")
        _raise_domain_error(response)
        return DayClose.model_validate(response.json())

    async def captures(self, from_seq: int, to_seq: int) -> list[CaptureRecord]:
        """Captures between two positions of the log."""
        response = await self._client.get(
            "/captures", params={"from_seq": from_seq, "to_seq": to_seq}
        )
        _raise_domain_error(response)
        return [CaptureRecord.model_validate(item) for item in response.json()]

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        response = await self._client.get("/payments/stuck", params={"older_than_s": older_than_s})
        _raise_domain_error(response)
        return [StuckPayment.model_validate(item) for item in response.json()]

    async def authorized(self, older_than_s: float) -> list[PaymentView]:
        """Return AUTHORIZED payments untouched for more than ``older_than_s``."""
        response = await self._client.get(
            "/payments/authorized", params={"older_than_s": older_than_s}
        )
        _raise_domain_error(response)
        return [PaymentView.model_validate(item) for item in response.json()]


class HttpBankProvider:
    """ProviderPort adapter that calls the issuing bank over HTTP.

    Every call has a deadline of its own, enforced here and not only by the
    transport, so a bank that holds the answer always ends in a timeout.
    """

    def __init__(
        self, client: httpx.AsyncClient, timeout_s: float = 2.0, prefix: str = "/bank"
    ) -> None:
        """Keep the client, the deadline of each call and the routes' prefix.

        ``/bank`` talks to the simulated bank directly; ``/provider`` talks to
        the integration layer, which routes to the real providers.
        """
        self._client = client
        self._timeout_s = timeout_s
        self._prefix = prefix

    async def _post(self, path: str, key: str, body: dict[str, object]) -> httpx.Response:
        """POST with the key; past the deadline raise :class:`httpx.TimeoutException`."""
        path = path.replace("/bank", self._prefix, 1)
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.post(
                    path, headers={IDEMPOTENCY_HEADER: key}, json=body
                )
                if response.status_code == 503:
                    raise httpx.ConnectError(f"provider unavailable: {response.text}")
                return response
        except TimeoutError as error:
            raise httpx.ReadTimeout(f"bank gave no answer in {self._timeout_s}s") from error

    async def authorize(
        self, key: str, card_token: str, amount_cents: int, method: str = "card"
    ) -> ProviderResult:
        """Reserve an amount without debiting it; repeating ``key`` never reserves twice."""
        response = await self._post(
            "/bank/authorizations",
            key,
            {"card_token": card_token, "amount_cents": amount_cents, "method": method},
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def capture(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Debit an amount from an existing hold; repeating ``key`` never debits twice."""
        response = await self._post(
            "/bank/captures", key, {"hold_id": hold_reference, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def release(self, key: str, hold_reference: str) -> ProviderResult:
        """Cancel a hold; repeating ``key`` never releases twice."""
        response = await self._post("/bank/releases", key, {"hold_id": hold_reference})
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def refund(self, key: str, hold_reference: str, amount_cents: int) -> ProviderResult:
        """Give back up to the captured amount; repeating ``key`` never refunds twice."""
        response = await self._post(
            "/bank/refunds", key, {"hold_id": hold_reference, "amount_cents": amount_cents}
        )
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())

    async def hold_status(self, hold_reference: str) -> str:
        """The bank's status of a hold: ACTIVE, CAPTURED, RELEASED or EXPIRED."""
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.get(f"{self._prefix}/holds/{hold_reference}")
        except TimeoutError as error:
            raise httpx.ReadTimeout(f"bank gave no answer in {self._timeout_s}s") from error
        response.raise_for_status()
        return response.json()["status"]

    async def fx_rate(self, pair: str) -> int:
        """Current exchange rate of ``pair``, in millionths."""
        path = "/provider/fx" if self._prefix == "/provider" else "/fx/rate"
        response = await self._client.get(path, params={"pair": pair})
        response.raise_for_status()
        return int(response.json()["rate_micros"])

    async def lookup(self, key: str) -> ProviderResult | None:
        """Ask the bank what ``key`` produced; ``None`` if it never received it."""
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.get(f"{self._prefix}/operations/{key}")
        except TimeoutError as error:
            raise httpx.ReadTimeout(f"bank gave no answer in {self._timeout_s}s") from error
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return ProviderResult.model_validate(response.json())
