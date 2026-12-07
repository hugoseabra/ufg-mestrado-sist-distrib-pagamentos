"""HTTP interface of the external simulator (issuing bank and token vault)."""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, PositiveInt

from ext_sim.bank import Bank
from paycore.contracts import ProviderResult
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


class BankCapture(BaseModel):
    """Request to debit an amount from an existing hold."""

    hold_id: str
    amount_cents: PositiveInt


def create_app(bank: Bank) -> FastAPI:
    """Build the simulator application around one bank instance."""
    app = FastAPI(title="ext_sim")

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
    async def authorize(request: BankAuthorization) -> ProviderResult:
        """Reserve an amount; the answer says whether the bank approved."""
        try:
            return bank.authorize(request.card_token, request.amount_cents)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/bank/captures")
    async def capture(request: BankCapture) -> ProviderResult:
        """Debit a hold; the answer says whether the bank approved."""
        try:
            return bank.capture(request.hold_id, request.amount_cents)
        except NotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    return app
