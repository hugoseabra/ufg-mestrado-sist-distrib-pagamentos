"""HTTP interface of the ledger service."""

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ledger.ports import LedgerStore
from paycore.contracts import (
    CaptureRecord,
    DayClose,
    NewPayment,
    PaymentView,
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


def _conflict(error: Exception) -> HTTPException:
    """409 whose detail tells the caller which rule refused the request."""
    code = {
        IdempotencyConflictError: "idempotency_conflict",
        StaleLockError: "stale_lock",
        InsufficientFundsError: "insufficient_funds",
        InvalidTransitionError: "invalid_transition",
        UnbalancedTransactionError: "unbalanced_transaction",
    }[type(error)]
    return HTTPException(status_code=409, detail={"code": code, "message": str(error)})


class Published(BaseModel):
    """Positions of events the publisher delivered to the bus."""

    seqs: list[int]


def create_app(store: LedgerStore) -> FastAPI:
    """Build the ledger application around one store."""
    app = FastAPI(title="ledger")

    @app.exception_handler(LedgerUnavailableError)
    async def unavailable(_: Request, error: LedgerUnavailableError) -> JSONResponse:
        """No primary or no quorum right now: 503, safe to retry with the same key."""
        return JSONResponse({"detail": str(error)}, status_code=503)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/payments", status_code=201)
    async def create_pending(payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING before any external call; a repeated key returns it."""
        try:
            return await store.create_pending(payment)
        except IdempotencyConflictError as error:
            raise _conflict(error) from error

    @app.get("/payments/stuck")
    async def stuck(older_than_s: float = 30.0) -> list[StuckPayment]:
        """PENDING and UNKNOWN payments the resolver should settle."""
        return await store.stuck(older_than_s)

    @app.get("/outbox/pending")
    async def pending_events(limit: int = 100) -> list[OutboxEvent]:
        """Events not yet published, in log order."""
        return await store.pending_events(limit)

    @app.post("/outbox/published", status_code=204)
    async def mark_published(request: Published) -> None:
        """Record that the publisher delivered these events."""
        await store.mark_published(request.seqs)

    @app.get("/outbox/last-seq")
    async def last_seq() -> dict[str, int]:
        """Position of the newest event, to measure how far the views lag (D11)."""
        return {"seq": await store.last_seq()}

    @app.get("/payments/authorized")
    async def authorized(older_than_s: float = 30.0) -> list[PaymentView]:
        """AUTHORIZED payments whose hold the resolver should check."""
        return await store.authorized(older_than_s)

    @app.get("/payments/{payment_id}")
    async def get_payment(payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        try:
            return await store.get_payment(payment_id)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/payments/{payment_id}/transitions")
    async def transition(payment_id: str, request: TransitionRequest) -> PaymentView:
        """Move a payment to a new state and append its entries as one unit."""
        try:
            return await store.transition(
                payment_id,
                request.target,
                request.idempotency_key,
                request.provider_reference,
                request.postings,
                request.request_hash,
                request.amount_cents,
                request.hold_expires_at,
                request.fences,
                request.client_time,
            )
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (
            IdempotencyConflictError,
            InvalidTransitionError,
            UnbalancedTransactionError,
            StaleLockError,
        ) as error:
            raise _conflict(error) from error

    @app.post("/transfers")
    async def post_transfer(request: TransferRequest) -> dict[str, str]:
        """Post a transaction outside any payment (a payout), once per key."""
        try:
            transaction_id = await store.post_transfer(
                request.idempotency_key,
                request.transaction_id,
                request.postings,
                request.fences,
                request.funded_account,
                request.event,
            )
        except (
            IdempotencyConflictError,
            UnbalancedTransactionError,
            StaleLockError,
            InsufficientFundsError,
        ) as error:
            raise _conflict(error) from error
        return {"transaction_id": transaction_id}

    @app.post("/days/{day}/close")
    async def close_day(day: str) -> DayClose:
        """Cut the day at the current position of the log (D16)."""
        return await store.close_day(day)

    @app.get("/captures")
    async def captures(from_seq: int, to_seq: int) -> list[CaptureRecord]:
        """Captures between two positions of the log, for reconciliation."""
        return await store.captures(from_seq, to_seq)

    @app.get("/accounts/{account_id}/balance")
    async def balance(account_id: str) -> dict[str, int]:
        """Credits minus debits of one account."""
        return {"balance_cents": await store.balance(account_id)}

    return app
