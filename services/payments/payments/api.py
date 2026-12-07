"""HTTP interface of the payment service."""

import os
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Response

from paycore.contracts import AuthorizeRequest, CaptureRequest, PaymentView, RefundRequest
from paycore.errors import (
    IdempotencyConflictError,
    InvalidTransitionError,
    NotFoundError,
    ProviderDeclinedError,
)
from paycore.faults import ArmRequest
from paycore.states import PaymentState
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key")]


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

    if faults_enabled:

        @app.post("/internal/faults", status_code=204)
        async def arm(request: ArmRequest) -> Response:
            """Test control: arm a breakpoint of this replica."""
            orchestrator.breakpoints.arm(request)
            return Response(status_code=204)

        @app.delete("/internal/faults", status_code=204)
        async def disarm() -> Response:
            """Test control: disarm every breakpoint of this replica."""
            orchestrator.breakpoints.clear()
            return Response(status_code=204)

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
        except IdempotencyConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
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
        except (InvalidTransitionError, IdempotencyConflictError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ProviderDeclinedError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/payments/{payment_id}/release")
    async def release(payment_id: str, idempotency_key: IdempotencyKey) -> PaymentView:
        """Cancel the reservation of an AUTHORIZED payment."""
        try:
            return await orchestrator.release(payment_id, idempotency_key)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (InvalidTransitionError, IdempotencyConflictError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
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
        except (InvalidTransitionError, IdempotencyConflictError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ProviderDeclinedError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/payments/{payment_id}")
    async def get_payment(payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        try:
            return await orchestrator.get(payment_id)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    return app
