"""HTTP interface of the external simulator (issuing bank and token vault)."""

import os
from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, PositiveInt

from ext_sim.bank import Bank
from ext_sim.faults import BankFaults, FaultMode, FaultRequest
from paycore.contracts import IDEMPOTENCY_HEADER, ProviderResult
from paycore.errors import NotFoundError


class TokenRequest(BaseModel):
    """Card to exchange for a token."""

    card_number: str


class TokenResponse(BaseModel):
    """Token that stands for the card from now on."""

    card_token: str


class BankAuthorization(BaseModel):
    """Request to reserve an amount on a tokenized card."""

    card_token: str
    amount_cents: PositiveInt


class OpenAccount(BaseModel):
    """Test control: create a cardholder account with an opening balance."""

    card_number: str
    balance_cents: int


class AccountView(BaseModel):
    """Balance of one account as the bank sees it."""

    card_number: str
    balance_cents: int
    held_cents: int
    available_cents: int


class MailMessage(BaseModel):
    """A message delivered to the simulator's mailbox (standing for e-mail and SMS)."""

    recipient: str
    event_id: str
    payment_id: str
    text: str


class BankRelease(BaseModel):
    """Request to cancel a hold."""

    hold_id: str


class ClockAdvance(BaseModel):
    """Test control: move the bank's clock forward."""

    seconds: float


class HoldView(BaseModel):
    """One hold as the bank sees it."""

    hold_id: str
    amount_cents: int
    captured_cents: int
    expires_at: float
    status: str


class BankCapture(BaseModel):
    """Request to debit an amount from an existing hold."""

    hold_id: str
    amount_cents: PositiveInt


IdempotencyKey = Annotated[str, Header(alias=IDEMPOTENCY_HEADER)]


def create_app(
    bank: Bank, faults_enabled: bool | None = None, faults: BankFaults | None = None
) -> FastAPI:
    """Build the simulator application around one bank instance.

    Failure controls exist only when ``faults_enabled`` (default: the
    ``FAULTS_ENABLED`` environment variable is ``1``).
    """
    if faults_enabled is None:
        faults_enabled = os.environ.get("FAULTS_ENABLED") == "1"
    app = FastAPI(title="ext_sim")
    faults = faults or BankFaults()

    async def _run(
        operation: str, call: Callable[[], ProviderResult | None]
    ) -> ProviderResult | None:
        """Apply the programmed failure, if any, around one bank operation."""
        armed = faults.take(operation)
        if armed is None:
            return call()
        if armed.mode is FaultMode.DROP:
            await faults.hold(armed.seconds)
            raise HTTPException(status_code=503, detail="dropped")
        if armed.mode is FaultMode.DELAY:
            await faults.hold(armed.seconds)
            return call()
        result = call()  # LOSE_REPLY: the bank did it; the answer never arrives in time
        await faults.hold(armed.seconds)
        return result

    if faults_enabled:

        @app.post("/control/faults", status_code=204)
        async def arm_fault(request: FaultRequest) -> Response:
            """Test control: program a failure for the next calls of one operation."""
            faults.arm(request)
            return Response(status_code=204)

        @app.post("/control/clock", status_code=204)
        async def advance_clock(request: ClockAdvance) -> Response:
            """Test control: move the bank's clock, so holds expire without waiting."""
            bank.advance_clock(request.seconds)
            return Response(status_code=204)

        @app.get("/control/hold-ttl")
        async def hold_ttl() -> dict[str, float]:
            """Test control: how long a new hold is valid."""
            return {"seconds": bank.hold_ttl_s}

        @app.delete("/control/faults", status_code=204)
        async def clear_faults() -> Response:
            """Test control: remove every programmed failure."""
            faults.clear()
            return Response(status_code=204)

    def _view(snapshot) -> AccountView:
        """Expose an account snapshot with its available balance."""
        return AccountView(
            card_number=snapshot.card_number,
            balance_cents=snapshot.balance_cents,
            held_cents=snapshot.held_cents,
            available_cents=snapshot.available_cents,
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/bank/accounts", status_code=201)
    async def open_account(request: OpenAccount) -> AccountView:
        """Test control: open an account, as the scenario's setup step."""
        bank.open_account(request.card_number, request.balance_cents)
        return _view(bank.account(request.card_number))

    @app.get("/bank/accounts")
    async def list_accounts() -> list[AccountView]:
        """Test control: every account, for the invariant checks."""
        return [_view(snapshot) for snapshot in bank.accounts()]

    @app.get("/bank/accounts/{card_number}")
    async def get_account(card_number: str) -> AccountView:
        """Test control: one account's balance and holds."""
        try:
            return _view(bank.account(card_number))
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/vault/tokens")
    async def tokenize(request: TokenRequest) -> TokenResponse:
        """Exchange a card number for a token."""
        try:
            return TokenResponse(card_token=bank.tokenize(request.card_number))
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/bank/authorizations")
    async def authorize(request: BankAuthorization, key: IdempotencyKey) -> ProviderResult:
        """Reserve an amount once per key; the answer says whether the bank approved."""
        try:
            return await _run(
                "authorize", lambda: bank.authorize(key, request.card_token, request.amount_cents)
            )
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/bank/captures")
    async def capture(request: BankCapture, key: IdempotencyKey) -> ProviderResult:
        """Debit a hold once per key; the answer says whether the bank approved."""
        try:
            return await _run(
                "capture", lambda: bank.capture(key, request.hold_id, request.amount_cents)
            )
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/bank/releases")
    async def release(request: BankRelease, key: IdempotencyKey) -> ProviderResult:
        """Cancel a hold once per key."""
        try:
            return await _run("release", lambda: bank.release(key, request.hold_id))
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/bank/refunds")
    async def refund(request: BankCapture, key: IdempotencyKey) -> ProviderResult:
        """Give back up to the captured amount, once per key."""
        try:
            return await _run(
                "refund", lambda: bank.refund(key, request.hold_id, request.amount_cents)
            )
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/bank/holds/{hold_id}")
    async def get_hold(hold_id: str) -> HoldView:
        """Status of one hold, by the bank's own clock."""
        try:
            snapshot = bank.hold(hold_id)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return HoldView(**snapshot.__dict__)

    mailbox: list[MailMessage] = []

    @app.post("/mailbox", status_code=201)
    async def deliver(message: MailMessage) -> Response:
        """Accept a message, unless a test programmed the mailbox to refuse it."""
        if faults.take("mailbox", message.event_id) is not None:
            raise HTTPException(status_code=503, detail="mailbox refused the message")
        mailbox.append(message)
        return Response(status_code=201)

    @app.get("/mailbox")
    async def read_mailbox(payment_id: str | None = None) -> list[MailMessage]:
        """Messages delivered, optionally for one payment (the test reads what arrived)."""
        return [m for m in mailbox if payment_id is None or m.payment_id == payment_id]

    @app.get("/bank/operations/{key}")
    async def lookup(key: str) -> ProviderResult:
        """Status query by key: what the operation sent with it produced."""
        result = await _run("lookup", lambda: bank.lookup(key))
        if result is None:
            raise HTTPException(status_code=404, detail=f"no operation with key {key}")
        return result

    return app
