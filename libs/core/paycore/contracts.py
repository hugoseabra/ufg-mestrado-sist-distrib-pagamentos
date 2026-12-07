"""Request and response contracts exchanged between services.

Money is always an integer number of cents; floating point never appears.
"""

from enum import StrEnum

from pydantic import BaseModel, PositiveInt

from paycore.events import OutboxEvent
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
    client_time: float | None = None


class AuthorizeRequest(BaseModel):
    """Client request to reserve an amount on a card."""

    merchant_id: str
    card_token: str
    amount_cents: PositiveInt
    currency: str = "BRL"
    method: str = "card"
    quote: str | None = None


class CaptureRequest(BaseModel):
    """Client request to debit an amount previously reserved."""

    amount_cents: PositiveInt


class RefundRequest(BaseModel):
    """Client request to give back part or all of a captured amount."""

    amount_cents: PositiveInt


class PayoutRequest(BaseModel):
    """Merchant payout: part of its balance to its bank account (RF7)."""

    merchant_id: str
    amount_cents: PositiveInt


class NewPayment(AuthorizeRequest):
    """Payment record the ledger writes as PENDING before the bank is called."""

    payment_id: str
    idempotency_key: str
    request_hash: str = ""


class TransitionRequest(BaseModel):
    """State change of a payment, with the entries that belong to it."""

    target: PaymentState
    idempotency_key: str
    provider_reference: str | None = None
    postings: list[Posting] = []
    request_hash: str | None = None
    amount_cents: int | None = None
    hold_expires_at: float | None = None
    fences: dict[str, int] | None = None
    client_time: float | None = None


class TransferRequest(BaseModel):
    """A ledger transaction that is not a payment's state change (a payout, D9).

    ``funded_account`` must hold at least what the transaction debits from it.
    """

    idempotency_key: str
    transaction_id: str
    postings: list[Posting]
    fences: dict[str, int] | None = None
    funded_account: str | None = None
    event: OutboxEvent | None = None


class PaymentView(BaseModel):
    """What every service reports about a payment."""

    payment_id: str
    state: PaymentState
    merchant_id: str
    card_token: str
    amount_cents: int
    currency: str
    provider_reference: str | None = None
    captured_cents: int = 0
    refunded_cents: int = 0
    hold_expires_at: float | None = None


class ProviderResult(BaseModel):
    """Normalized answer of an external provider.

    ``expires_at`` is the provider's own deadline for a hold, in its clock
    (seconds since the epoch); it is information, never used to order events.
    """

    approved: bool
    reference: str | None = None
    reason: str | None = None
    expires_at: float | None = None


class DayClose(BaseModel):
    """The cut of one day: the entries between two positions of the log (D16)."""

    day: str
    from_seq: int
    to_seq: int


class CaptureRecord(BaseModel):
    """A capture as the ledger recorded it, for reconciliation (D12)."""

    key: str
    payment_id: str
    merchant_id: str
    amount_cents: int
    seq: int
    reference: str | None = None


class StuckPayment(BaseModel):
    """A payment left PENDING or UNKNOWN, with what the resolver needs to settle it."""

    payment_id: str
    idempotency_key: str
    state: PaymentState
    card_token: str
    amount_cents: int


def operation_of(target: PaymentState) -> str:
    """Name the operation a state change belongs to; a key serves one operation only."""
    return {
        PaymentState.CAPTURED: "capture",
        PaymentState.RELEASED: "release",
        PaymentState.EXPIRED: "expire",
        PaymentState.REFUNDED: "refund",
    }.get(target, "authorize")
