"""HTTP interface of the payment service."""

from typing import Annotated

from fastapi import FastAPI, Header, HTTPException

from paycore.contracts import AuthorizeRequest, CaptureRequest, PaymentView
from paycore.errors import InvalidTransitionError, NotFoundError, ProviderDeclinedError
from payments.orchestrator import PaymentOrchestrator

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key")]


def create_app(orchestrator: PaymentOrchestrator) -> FastAPI:
    """Build the payment application around one orchestrator."""
    app = FastAPI(title="payments")

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/payments", status_code=201)
    async def authorize(request: AuthorizeRequest, idempotency_key: IdempotencyKey) -> PaymentView:
        """Reserve an amount on a card."""
        return await orchestrator.authorize(request, idempotency_key)

    @app.post("/payments/{payment_id}/capture")
    async def capture(
        payment_id: str, request: CaptureRequest, idempotency_key: IdempotencyKey
    ) -> PaymentView:
        """Debit an amount previously reserved."""
        try:
            return await orchestrator.capture(payment_id, request.amount_cents, idempotency_key)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except InvalidTransitionError as error:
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
