"""Provider routes of the simulator: card acquirers and instant-transfer providers.

Two card providers (``bank``, the primary acquirer, and ``backup``) reach the
same issuing bank, so a payment can be routed to either. Two transfer
providers (``transfer`` and ``transfer-backup``) stand for a local payment
method with confirmation later, by a signed notice (webhook). Any provider
can be taken down by a test.
"""

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Protocol

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, PositiveInt

from ext_sim.bank import Bank
from paycore.contracts import IDEMPOTENCY_HEADER, ProviderResult
from paycore.errors import NotFoundError

CARD_PROVIDERS = ("bank", "backup")
TRANSFER_PROVIDERS = ("transfer", "transfer-backup")
SIGNATURE_HEADER = "X-Signature"

IdempotencyKey = Annotated[str, Header(alias=IDEMPOTENCY_HEADER)]
Runner = Callable[[str, Callable[[], ProviderResult | None]], Awaitable[ProviderResult | None]]


class BankAuthorization(BaseModel):
    """Request to reserve an amount on a tokenized card."""

    card_token: str
    amount_cents: PositiveInt


class BankCapture(BaseModel):
    """Request to debit (or refund) an amount of an existing hold."""

    hold_id: str
    amount_cents: PositiveInt


class BankRelease(BaseModel):
    """Request to cancel a hold."""

    hold_id: str


class HoldView(BaseModel):
    """One hold as the bank sees it."""

    hold_id: str
    amount_cents: int
    captured_cents: int
    expires_at: float
    status: str


class TransferConfirmation(BaseModel):
    """Test control: how the transfer provider settles one transfer."""

    approve: bool = True
    times: int = 1


class PlantRequest(BaseModel):
    """Test control: a divergence to plant in the settlement report.

    ``drop`` removes the row of ``key``; ``amount`` changes its amount by
    ``delta_cents``; ``extra`` adds a row the platform never sent.
    """

    kind: str
    key: str
    delta_cents: int = 0
    amount_cents: int = 0


class RateRequest(BaseModel):
    """Test control: an exchange rate, in millionths."""

    pair: str
    rate_micros: int


class PlantedDivergences:
    """Divergences a test planted in the settlement report."""

    def __init__(self) -> None:
        """Start with none."""
        self._planted: list[PlantRequest] = []

    def add(self, request: PlantRequest) -> None:
        """Plant one more divergence."""
        self._planted.append(request)

    def apply(self, report: list[dict]) -> list[dict]:
        """The report as the bank sends it, with the planted divergences."""
        rows = [dict(row) for row in report]
        for plant in self._planted:
            if plant.kind == "drop":
                rows = [r for r in rows if r["key"] != plant.key]
            elif plant.kind == "amount":
                for r in rows:
                    if r["key"] == plant.key:
                        r["amount_cents"] += plant.delta_cents
            elif plant.kind == "extra":
                rows.append(
                    {
                        "key": plant.key,
                        "kind": "capture",
                        "reference": f"hold_{plant.key}",
                        "amount_cents": plant.amount_cents,
                    }
                )
        return rows


def sign(secret: str, body: bytes) -> str:
    """HMAC-SHA256 of a notice, as the provider signs it."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class WebhookSender(Protocol):
    """Delivers a provider's notice to the platform."""

    async def __call__(
        self, provider: str, key: str, result: ProviderResult, amount_cents: int
    ) -> None:
        """Send one notice."""
        ...


class HttpWebhook:
    """Posts signed notices to the platform's integration layer."""

    def __init__(self, url: str, secret: str) -> None:
        """Keep where to post and the shared secret."""
        self._url = url
        self._secret = secret

    async def __call__(
        self, provider: str, key: str, result: ProviderResult, amount_cents: int
    ) -> None:
        """Send one signed notice."""
        body = notice_body(key, result, amount_cents)
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(
                f"{self._url}/{provider}",
                content=body,
                headers={SIGNATURE_HEADER: sign(self._secret, body)},
            )


def notice_body(key: str, result: ProviderResult, amount_cents: int) -> bytes:
    """The notice's bytes, exactly as signed."""
    return json.dumps(
        {
            "key": key,
            "approved": result.approved,
            "reference": result.reference,
            "reason": result.reason,
            "amount_cents": amount_cents,
        },
        sort_keys=True,
    ).encode()


def _guard(prefix: str, down: set[str]) -> None:
    """A provider taken down answers 503 at once, without doing anything."""
    if prefix in down:
        raise HTTPException(status_code=503, detail=f"provider {prefix} is down")


def _mount_card_provider(
    app: FastAPI, prefix: str, bank: Bank, run: Runner, down: set[str]
) -> None:
    """Card acquirer routes under ``/{prefix}``."""

    def not_found(error: NotFoundError) -> HTTPException:
        return HTTPException(status_code=404, detail=str(error))

    @app.post(f"/{prefix}/authorizations", name=f"{prefix}_authorize")
    async def authorize(request: BankAuthorization, key: IdempotencyKey) -> ProviderResult:
        """Reserve an amount once per key."""
        _guard(prefix, down)
        try:
            return await run(
                "authorize", lambda: bank.authorize(key, request.card_token, request.amount_cents)
            )
        except NotFoundError as error:
            raise not_found(error) from error

    @app.post(f"/{prefix}/captures", name=f"{prefix}_capture")
    async def capture(request: BankCapture, key: IdempotencyKey) -> ProviderResult:
        """Debit a hold once per key."""
        _guard(prefix, down)
        try:
            return await run(
                "capture", lambda: bank.capture(key, request.hold_id, request.amount_cents)
            )
        except NotFoundError as error:
            raise not_found(error) from error

    @app.post(f"/{prefix}/releases", name=f"{prefix}_release")
    async def release(request: BankRelease, key: IdempotencyKey) -> ProviderResult:
        """Cancel a hold once per key."""
        _guard(prefix, down)
        try:
            return await run("release", lambda: bank.release(key, request.hold_id))
        except NotFoundError as error:
            raise not_found(error) from error

    @app.post(f"/{prefix}/refunds", name=f"{prefix}_refund")
    async def refund(request: BankCapture, key: IdempotencyKey) -> ProviderResult:
        """Give back up to the captured amount, once per key."""
        _guard(prefix, down)
        try:
            return await run(
                "refund", lambda: bank.refund(key, request.hold_id, request.amount_cents)
            )
        except NotFoundError as error:
            raise not_found(error) from error

    @app.get(f"/{prefix}/holds/{{hold_id}}", name=f"{prefix}_hold")
    async def get_hold(hold_id: str) -> HoldView:
        """Status of one hold, by the bank's own clock."""
        _guard(prefix, down)
        try:
            return HoldView(**bank.hold(hold_id).__dict__)
        except NotFoundError as error:
            raise not_found(error) from error

    @app.get(f"/{prefix}/operations/{{key}}", name=f"{prefix}_lookup")
    async def lookup(key: str) -> ProviderResult:
        """Status query by key: what the operation sent with it produced."""
        _guard(prefix, down)
        result = await run("lookup", lambda: bank.lookup(key))
        if result is None:
            raise HTTPException(status_code=404, detail=f"no operation with key {key}")
        return result


def _mount_transfer_provider(
    app: FastAPI,
    prefix: str,
    bank: Bank,
    run: Runner,
    down: set[str],
    pending: dict[str, tuple[str, str, int]],
) -> None:
    """Instant-transfer provider routes under ``/{prefix}``: accepted now, confirmed later."""

    @app.post(f"/{prefix}/payments", name=f"{prefix}_pay")
    async def pay(request: BankAuthorization, key: IdempotencyKey) -> JSONResponse:
        """Accept a transfer; the outcome comes later, by notice."""
        _guard(prefix, down)

        def accept() -> ProviderResult:
            done = bank.lookup(key)
            if done is not None:
                return done
            pending.setdefault(key, (prefix, request.card_token, request.amount_cents))
            return ProviderResult(approved=False, reason="pending")

        result = await run("transfer", accept)
        status = 202 if result.reason == "pending" else 200
        return JSONResponse(result.model_dump(), status_code=status)

    @app.get(f"/{prefix}/operations/{{key}}", name=f"{prefix}_lookup")
    async def lookup(key: str) -> ProviderResult:
        """Status query: settled, still pending, or never received (404)."""
        _guard(prefix, down)
        done = bank.lookup(key)
        if done is not None:
            return done
        if key in pending:
            return ProviderResult(approved=False, reason="pending")
        raise HTTPException(status_code=404, detail=f"no transfer with key {key}")
