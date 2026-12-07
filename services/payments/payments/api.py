"""HTTP interface of the payment service."""

import os
from typing import Annotated

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from paycore.contracts import (
    AuthorizeRequest,
    CaptureRequest,
    PaymentView,
    PayoutRequest,
    ProviderResult,
    RefundRequest,
)
from paycore.errors import (
    AccountClosedError,
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidTransitionError,
    LedgerUnavailableError,
    NotFoundError,
    ProviderDeclinedError,
    StaleLockError,
)
from paycore.events import InterregionTransfer
from paycore.faults import ArmRequest
from paycore.load import SingleServer
from paycore.locks import LockTimeoutError
from paycore.quotes import QuoteExpiredError, QuoteInvalidError
from paycore.states import PaymentState
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key")]


class QuoteRequest(BaseModel):
    """Ask for a locked exchange rate."""

    pair: str
    amount_cents: int


class QuoteResponse(BaseModel):
    """A locked rate and the token to bring back with the payment."""

    quote: str
    pair: str
    rate_micros: int
    amount_cents: int
    converted_cents: int
    expires_at: float


class RegionTransferRequest(BaseModel):
    """Money from a merchant of this region to a merchant of another."""

    from_merchant: str
    to_merchant: str
    to_region: str
    amount_cents: int


class Confirmation(BaseModel):
    """Outcome of an authorization, reported later by its provider."""

    key: str
    approved: bool
    reference: str | None = None
    reason: str | None = None


class ClockSkew(BaseModel):
    """Test control: how far ahead this replica's clock runs."""

    skew_s: float


class Pause(BaseModel):
    """Test control: freeze for ``seconds`` right after taking a lock."""

    seconds: float


def create_app(
    orchestrator: PaymentOrchestrator,
    resolver: PendingResolver | None = None,
    faults_enabled: bool | None = None,
) -> FastAPI:
    """Build the payment application around one orchestrator.

    With ``faults_enabled`` (default: ``FAULTS_ENABLED=1``) tests can arm
    breakpoints (``/internal/faults``) and run the resolver on demand
    (``/internal/resolver/run``), instead of waiting for its schedule.
    """
    if faults_enabled is None:
        faults_enabled = os.environ.get("FAULTS_ENABLED") == "1"
    app = FastAPI(title="payments")

    @app.exception_handler(LedgerUnavailableError)
    async def unavailable(_: Request, error: LedgerUnavailableError) -> JSONResponse:
        """The ledger cannot confirm now (election, no quorum): resend with the same key."""
        return JSONResponse({"detail": str(error)}, status_code=503)

    @app.exception_handler(httpx.TimeoutException)
    async def provider_silent(_: Request, error: httpx.TimeoutException) -> JSONResponse:
        """The provider gave no answer in time: the outcome is unknown, resend with the same key."""
        return JSONResponse({"detail": str(error)}, status_code=504)

    if faults_enabled:

        @app.post("/internal/faults", status_code=204)
        async def arm(request: ArmRequest) -> Response:
            """Test control: arm a breakpoint of this replica."""
            orchestrator.breakpoints.arm(request)
            return Response(status_code=204)

        @app.post("/internal/clock", status_code=204)
        async def skew_clock(request: ClockSkew) -> Response:
            """Test control: run this replica's clock ahead (D7, D16)."""
            orchestrator.clock_skew_s = request.skew_s
            return Response(status_code=204)

        @app.post("/internal/pause-after-lock", status_code=204)
        async def pause_after_lock(request: Pause) -> Response:
            """Test control: freeze while holding a lock, as a stalled process would."""
            orchestrator.paused_after_lock_s = request.seconds
            return Response(status_code=204)

        @app.delete("/internal/faults", status_code=204)
        async def disarm() -> Response:
            """Test control: disarm every breakpoint of this replica."""
            orchestrator.breakpoints.clear()
            return Response(status_code=204)

    worker = SingleServer(float(os.environ.get("SERVICE_TIME_S", "0.02")))

    @app.get("/internal/work")
    async def work() -> dict[str, float]:
        """Zoom 5: one unit of work on this replica's single server (M/M/1)."""
        await worker.serve()
        return {"busy_s": worker.busy_s}

    if resolver is not None:

        @app.post("/internal/resolver/run")
        async def run_resolver(older_than_s: float = 30.0) -> list[PaymentView]:
            """Settle the payments stuck PENDING or UNKNOWN for more than ``older_than_s``."""
            return await resolver.run_once(older_than_s)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/payments", status_code=201)
    async def authorize(
        request: AuthorizeRequest, idempotency_key: IdempotencyKey, response: Response
    ) -> PaymentView:
        """Reserve an amount on a card; UNKNOWN answers 202 (outcome still open)."""
        try:
            view = await orchestrator.authorize(request, idempotency_key)
        except (IdempotencyConflictError, QuoteInvalidError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except QuoteExpiredError as error:
            raise HTTPException(
                status_code=409, detail=f"quote_expired: ask for a new quote ({error})"
            ) from error
        if view.state is PaymentState.UNKNOWN:
            response.status_code = 202
        return view

    @app.post("/payments/{payment_id}/capture")
    async def capture(
        payment_id: str, request: CaptureRequest, idempotency_key: IdempotencyKey
    ) -> PaymentView:
        """Debit an amount previously reserved."""
        try:
            return await orchestrator.capture(payment_id, request.amount_cents, idempotency_key)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (InvalidTransitionError, IdempotencyConflictError, StaleLockError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except LockTimeoutError as error:
            raise HTTPException(status_code=503, detail="account busy, try again") from error
        except ProviderDeclinedError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/payments/{payment_id}/release")
    async def release(payment_id: str, idempotency_key: IdempotencyKey) -> PaymentView:
        """Cancel the reservation of an AUTHORIZED payment."""
        try:
            return await orchestrator.release(payment_id, idempotency_key)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (InvalidTransitionError, IdempotencyConflictError, StaleLockError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except LockTimeoutError as error:
            raise HTTPException(status_code=503, detail="account busy, try again") from error
        except ProviderDeclinedError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/payments/{payment_id}/refund")
    async def refund(
        payment_id: str, request: RefundRequest, idempotency_key: IdempotencyKey
    ) -> PaymentView:
        """Give back up to the captured amount."""
        try:
            return await orchestrator.refund(payment_id, request.amount_cents, idempotency_key)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (InvalidTransitionError, IdempotencyConflictError, StaleLockError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except LockTimeoutError as error:
            raise HTTPException(status_code=503, detail="account busy, try again") from error
        except ProviderDeclinedError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/quotes")
    async def quote(request: QuoteRequest) -> QuoteResponse:
        """Lock an exchange rate for a while (D17)."""
        locked, token = await orchestrator.quote(request.pair, request.amount_cents)
        return QuoteResponse(quote=token, **locked.model_dump())

    @app.post("/interregion/transfers", status_code=201)
    async def send_to_region(
        request: RegionTransferRequest, idempotency_key: IdempotencyKey
    ) -> InterregionTransfer:
        """Send money to another region; it arrives when the bridge delivers it."""
        try:
            return await orchestrator.send_to_region(
                request.from_merchant,
                request.to_merchant,
                request.to_region,
                request.amount_cents,
                idempotency_key,
            )
        except (InsufficientFundsError, StaleLockError, IdempotencyConflictError) as error:
            raise HTTPException(
                status_code=409, detail=f"{type(error).__name__}: {error}"
            ) from error

    @app.post("/internal/interregion/receive")
    async def receive_from_region(transfer: InterregionTransfer) -> dict[str, str]:
        """The bridge delivers money sent from another region."""
        try:
            return {"transaction_id": await orchestrator.receive_from_region(transfer)}
        except AccountClosedError as error:
            raise HTTPException(status_code=409, detail=f"account_closed: {error}") from error

    @app.post("/internal/interregion/compensate")
    async def compensate(transfer: InterregionTransfer) -> dict[str, str]:
        """The other region refused: give the money back."""
        return {"transaction_id": await orchestrator.compensate_region_transfer(transfer)}

    @app.post("/internal/confirmations")
    async def confirmation(request: Confirmation) -> PaymentView:
        """A provider's notice, relayed by the integration layer (D14)."""
        result = ProviderResult(
            approved=request.approved, reference=request.reference, reason=request.reason
        )
        return await orchestrator.confirm(request.key, result)

    @app.post("/payouts", status_code=201)
    async def payout(request: PayoutRequest, idempotency_key: IdempotencyKey) -> dict[str, str]:
        """Transfer part of a merchant's balance, once per key."""
        try:
            transaction_id = await orchestrator.payout(
                request.merchant_id, request.amount_cents, idempotency_key
            )
        except (InsufficientFundsError, StaleLockError, IdempotencyConflictError) as error:
            raise HTTPException(
                status_code=409, detail=f"{type(error).__name__}: {error}"
            ) from error
        except LockTimeoutError as error:
            raise HTTPException(status_code=503, detail="account busy, try again") from error
        return {"transaction_id": transaction_id}

    @app.get("/payments/{payment_id}")
    async def get_payment(payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        try:
            return await orchestrator.get(payment_id)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    return app
