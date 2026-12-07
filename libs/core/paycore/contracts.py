"""Request and response contracts exchanged between services.

Money is always an integer number of cents; floating point never appears.
"""

from enum import StrEnum

from pydantic import BaseModel, PositiveInt

from paycore.states import PaymentState

IDEMPOTENCY_HEADER = "Idempotency-Key"
API_KEY_HEADER = "X-Api-Key"


class Direction(StrEnum):
    """Side of a ledger entry."""

    DEBIT = "debit"
    CREDIT = "credit"


class Posting(BaseModel):
    """One line of a ledger transaction, before it receives a sequence number."""

    account_id: str
    direction: Direction
    amount_cents: PositiveInt


class Entry(Posting):
    """A posting already written to the ledger; ``seq`` is its position in the log."""

    seq: int
    transaction_id: str


class AuthorizeRequest(BaseModel):
    """Client request to reserve an amount on a card."""

    merchant_id: str
    card_token: str
    amount_cents: PositiveInt
    currency: str = "BRL"


class CaptureRequest(BaseModel):
    """Client request to debit an amount previously reserved."""

    amount_cents: PositiveInt


class NewPayment(AuthorizeRequest):
    """Payment record the ledger writes as PENDING before the bank is called."""

    payment_id: str
    idempotency_key: str


class TransitionRequest(BaseModel):
    """State change of a payment, with the entries that belong to it."""

    target: PaymentState
    idempotency_key: str
    provider_reference: str | None = None
    postings: list[Posting] = []


class PaymentView(BaseModel):
    """What every service reports about a payment."""

    payment_id: str
    state: PaymentState
    merchant_id: str
    card_token: str
    amount_cents: int
    currency: str
    provider_reference: str | None = None


class ProviderResult(BaseModel):
    """Normalized answer of an external provider."""

    approved: bool
    reference: str | None = None
    reason: str | None = None
