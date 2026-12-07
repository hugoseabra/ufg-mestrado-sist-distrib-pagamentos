"""HTTP interface of the external simulator (issuing bank and token vault)."""

import os
from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel

from ext_sim.bank import Bank
from ext_sim.faults import BankFaults, FaultMode, FaultRequest
from ext_sim.providers import (
    CARD_PROVIDERS,
    TRANSFER_PROVIDERS,
    HttpWebhook,
    PlantedDivergences,
    PlantRequest,
    RateRequest,
    TransferConfirmation,
    WebhookSender,
    _mount_card_provider,
    _mount_transfer_provider,
)
from paycore.contracts import IDEMPOTENCY_HEADER, ProviderResult
from paycore.errors import NotFoundError


class TokenRequest(BaseModel):
    """Card to exchange for a token."""

    card_number: str


class TokenResponse(BaseModel):
    """Token that stands for the card from now on."""

    card_token: str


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


class ClockAdvance(BaseModel):
    """Test control: move the bank's clock forward."""

    seconds: float


IdempotencyKey = Annotated[str, Header(alias=IDEMPOTENCY_HEADER)]


def create_app(
    bank: Bank,
    faults_enabled: bool | None = None,
    faults: BankFaults | None = None,
    webhook: "WebhookSender | None" = None,
) -> FastAPI:
    """Build the simulator application around one bank instance.

    Failure controls exist only when ``faults_enabled`` (default: the
    ``FAULTS_ENABLED`` environment variable is ``1``).
    """
    if faults_enabled is None:
        faults_enabled = os.environ.get("FAULTS_ENABLED") == "1"
    app = FastAPI(title="ext_sim")
    faults = faults or BankFaults()
    down: set[str] = set()
    pending: dict[str, tuple[str, str, int]] = {}
    planted = PlantedDivergences()
    rates: dict[str, int] = {"USDBRL": 5_000_000}
    send_webhook = webhook or HttpWebhook(
        os.environ.get("WEBHOOK_URL", "http://integration:8000/webhooks"),
        os.environ.get("WEBHOOK_SECRET", "sim-secret"),
    )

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

        @app.post("/control/providers/{name}/{state}", status_code=204)
        async def provider_state(name: str, state: str) -> Response:
            """Test control: take a provider ``down`` or bring it back ``up``."""
            (down.add if state == "down" else down.discard)(name)
            return Response(status_code=204)

        @app.post("/control/transfers/{key}/confirm")
        async def confirm_transfer(key: str, request: TransferConfirmation) -> ProviderResult:
            """Test control: the transfer provider settles ``key`` and calls the webhook.

            ``times`` > 1 delivers the same notice again (a duplicate).
            """
            provider, token, amount = pending[key]
            result = bank.transfer(key, token, amount, request.approve)
            for _ in range(request.times):
                await send_webhook(provider, key, result, amount)
            return result

        @app.post("/control/settlement", status_code=204)
        async def plant(request: PlantRequest) -> Response:
            """Test control: plant a divergence in the next settlement reports."""
            planted.add(request)
            return Response(status_code=204)

        @app.post("/control/fx", status_code=204)
        async def set_rate(request: RateRequest) -> Response:
            """Test control: change an exchange rate."""
            rates[request.pair] = request.rate_micros
            return Response(status_code=204)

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

    for prefix in CARD_PROVIDERS:
        _mount_card_provider(app, prefix, bank, _run, down)
    for prefix in TRANSFER_PROVIDERS:
        _mount_transfer_provider(app, prefix, bank, _run, down, pending)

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

    @app.get("/settlement")
    async def settlement() -> list[dict]:
        """The settlement report: what the bank says it moved (with any planted divergence)."""
        return planted.apply(bank.settlement())

    @app.get("/fx/rate")
    async def fx_rate(pair: str) -> dict[str, object]:
        """Current exchange rate of ``pair`` (for example ``USDBRL``), in millionths."""
        return {"pair": pair, "rate_micros": rates.get(pair, 5_000_000)}

    return app
