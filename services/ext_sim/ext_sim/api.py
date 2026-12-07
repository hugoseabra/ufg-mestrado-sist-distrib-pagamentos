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


class BankCapture(BaseModel):
    """Request to debit an amount from an existing hold."""

    hold_id: str
    amount_cents: PositiveInt


def create_app(bank: Bank) -> FastAPI:
    """Build the simulator application around one bank instance."""
    app = FastAPI(title="ext_sim")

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
