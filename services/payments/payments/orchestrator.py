"""Payment orchestrator.

Runs the steps of a payment in order. It keeps no state of its own: everything
that must survive goes to the ledger, so any replica can continue the work.
"""

import uuid

from paycore.contracts import AuthorizeRequest, Direction, NewPayment, PaymentView, Posting
from paycore.errors import ProviderDeclinedError
from paycore.ports import LedgerPort, ProviderPort
from paycore.states import PaymentState, assert_transition

CLEARING_ACCOUNT = "clearing:bank"


class PaymentOrchestrator:
    """Coordinates the ledger and the external provider for each operation."""

    def __init__(self, ledger: LedgerPort, provider: ProviderPort) -> None:
        """Receive the ports the orchestrator depends on."""
        self._ledger = ledger
        self._provider = provider

    async def authorize(self, request: AuthorizeRequest, idempotency_key: str) -> PaymentView:
        """Reserve the amount on the card.

        The payment is written as PENDING before the bank is called, so a crash
        between the two steps leaves a trace that can be resolved later.
        """
        payment = NewPayment(
            payment_id=f"pay_{uuid.uuid4().hex}",
            idempotency_key=idempotency_key,
            **request.model_dump(),
        )
        await self._ledger.create_pending(payment)
        result = await self._provider.authorize(
            idempotency_key, request.card_token, request.amount_cents
        )
        target = PaymentState.AUTHORIZED if result.approved else PaymentState.DECLINED
        return await self._ledger.transition(
            payment.payment_id, target, idempotency_key, provider_reference=result.reference
        )

    async def capture(
        self, payment_id: str, amount_cents: int, idempotency_key: str
    ) -> PaymentView:
        """Debit a reserved amount and post the matching ledger transaction.

        The state is checked before the bank is called: a capture the ledger
        would refuse must never reach the bank, or the bank would hold a debit
        the ledger does not know about.

        Raises:
            InvalidTransitionError: the payment cannot be captured in its state.
            ProviderDeclinedError: the bank refused the capture.
        """
        payment = await self._ledger.get_payment(payment_id)
        assert_transition(payment.state, PaymentState.CAPTURED)
        result = await self._provider.capture(
            idempotency_key, payment.provider_reference or "", amount_cents
        )
        if not result.approved:
            raise ProviderDeclinedError(result.reason or "capture_declined")
        postings = [
            Posting(
                account_id=CLEARING_ACCOUNT, direction=Direction.DEBIT, amount_cents=amount_cents
            ),
            Posting(
                account_id=f"merchant:{payment.merchant_id}",
                direction=Direction.CREDIT,
                amount_cents=amount_cents,
            ),
        ]
        return await self._ledger.transition(
            payment_id, PaymentState.CAPTURED, idempotency_key, postings=postings
        )

    async def get(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        return await self._ledger.get_payment(payment_id)
