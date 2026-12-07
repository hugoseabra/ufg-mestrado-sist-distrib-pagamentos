"""Events published from the ledger's outbox (D3, D12).

Every state change of a payment produces one event, written in the same
local transaction as the change. ``seq`` is the event's position in the
ledger's log; consumers order by it, never by a clock (D7).
"""

from pydantic import BaseModel

from paycore.states import PaymentState

TOPIC_PAYMENTS = "payments.events"
TOPIC_RETRY = "payments.events.retry"
TOPIC_DEAD = "payments.events.dead"
TOPIC_FRAUD = "fraud.alerts"
TOPIC_INTERREGION = "interregion.transfers"


class PaymentEvent(BaseModel):
    """A payment reached ``state``; ``event_id`` is the same every time it is published."""

    event_id: str
    seq: int = 0
    type: str
    payment_id: str
    merchant_id: str
    card_token: str
    state: PaymentState
    amount_cents: int
    captured_cents: int = 0
    refunded_cents: int = 0
    attempt: int = 0

    @classmethod
    def of(cls, view: object) -> "PaymentEvent":
        """Build the event of a payment view that just changed state."""
        state = PaymentState(view.state)  # type: ignore[attr-defined]
        return cls(
            event_id=f"{view.payment_id}:{state.value}",  # type: ignore[attr-defined]
            type=f"payment.{state.value.lower()}",
            payment_id=view.payment_id,  # type: ignore[attr-defined]
            merchant_id=view.merchant_id,  # type: ignore[attr-defined]
            card_token=view.card_token,  # type: ignore[attr-defined]
            state=state,
            amount_cents=view.amount_cents,  # type: ignore[attr-defined]
            captured_cents=view.captured_cents,  # type: ignore[attr-defined]
            refunded_cents=view.refunded_cents,  # type: ignore[attr-defined]
        )


class OutboxEvent(BaseModel):
    """One row of the ledger's outbox: what to publish, where, under which key."""

    seq: int = 0
    topic: str
    key: str
    payload: dict

    @classmethod
    def of_payment(cls, view: object) -> "OutboxEvent":
        """The outbox row of a payment's state change."""
        event = PaymentEvent.of(view)
        return cls(
            topic=TOPIC_PAYMENTS, key=event.payment_id, payload=event.model_dump(mode="json")
        )


class InterregionTransfer(BaseModel):
    """Money leaving this region for an account of another region (D9, D15)."""

    event_id: str
    key: str
    from_region: str
    to_region: str
    from_merchant: str
    to_merchant: str
    amount_cents: int


class FraudAlert(BaseModel):
    """Suspicion raised by the deep fraud analysis."""

    alert_id: str
    card_token: str
    count: int
    window_s: int
