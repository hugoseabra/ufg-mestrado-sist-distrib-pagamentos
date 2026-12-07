"""Payment orchestrator.

Runs the steps of a payment in order. It keeps no state of its own: everything
that must survive goes to the ledger, so any replica can continue the work.

The idempotency key travels through every step (D4): the ledger records it
with the payment, and the bank is called with it, so repeating any request
with its key never reserves or debits twice.
"""

import hashlib

import httpx

from paycore.contracts import (
    AuthorizeRequest,
    Direction,
    NewPayment,
    PaymentView,
    Posting,
    ProviderResult,
)
from paycore.errors import InvalidTransitionError, ProviderDeclinedError
from paycore.faults import Breakpoints
from paycore.ports import LedgerPort, ProviderPort
from paycore.states import PaymentState, assert_transition

CLEARING_ACCOUNT = "clearing:bank"
AFTER_BANK_AUTHORIZE = "payments.after_bank_authorize"


def payment_id_for(key: str) -> str:
    """Derive the payment id from its authorization key, so every retry names the same payment."""
    return f"pay_{hashlib.sha256(key.encode()).hexdigest()[:24]}"


def request_hash(request: AuthorizeRequest | int) -> str:
    """Digest of a request body; the same key with another body is a conflict."""
    body = request.model_dump_json() if isinstance(request, AuthorizeRequest) else str(request)
    return hashlib.sha256(body.encode()).hexdigest()


class PaymentOrchestrator:
    """Coordinates the ledger and the external provider for each operation."""

    def __init__(
        self,
        ledger: LedgerPort,
        provider: ProviderPort,
        breakpoints: Breakpoints | None = None,
    ) -> None:
        """Receive the ports the orchestrator depends on."""
        self._ledger = ledger
        self._provider = provider
        self.breakpoints = breakpoints or Breakpoints()

    async def authorize(self, request: AuthorizeRequest, idempotency_key: str) -> PaymentView:
        """Reserve the amount on the card, once per key.

        The payment is written as PENDING before the bank is called, so a crash
        between the two steps leaves a trace the resolver settles later. A key
        already settled returns the stored payment; one still PENDING or UNKNOWN
        asks the bank again with the same key, which cannot reserve twice.

        Raises:
            IdempotencyConflictError: the key was used with a different body.
        """
        payment = await self._ledger.create_pending(
            NewPayment(
                payment_id=payment_id_for(idempotency_key),
                idempotency_key=idempotency_key,
                request_hash=request_hash(request),
                **request.model_dump(),
            )
        )
        if payment.state not in (PaymentState.PENDING, PaymentState.UNKNOWN):
            return payment
        return await self._settle_authorization(
            payment.payment_id, idempotency_key, request.card_token, request.amount_cents
        )

    async def settle(self, payment_id: str, key: str, card_token: str, amount: int) -> PaymentView:
        """Finish a PENDING or UNKNOWN authorization by asking the bank about its key.

        Used by the resolver: the bank answers what ``key`` produced. A key the
        bank never received means the request never left; the payment is declined.
        """
        try:
            result = await self._provider.lookup(key)
        except httpx.HTTPError:
            return await self._ledger.get_payment(payment_id)
        if result is None:
            result = ProviderResult(approved=False, reason="never_received_by_bank")
        return await self._record_authorization(payment_id, key, result)

    async def _settle_authorization(
        self, payment_id: str, key: str, card_token: str, amount: int
    ) -> PaymentView:
        """Call the bank with the key and record the answer, or UNKNOWN if none came."""
        try:
            result = await self._provider.authorize(key, card_token, amount)
        except httpx.HTTPError:
            # No answer: the bank may or may not have reserved. Never assume either (D9).
            return await self._record(payment_id, PaymentState.UNKNOWN, key)
        self.breakpoints.hit(AFTER_BANK_AUTHORIZE)
        return await self._record_authorization(payment_id, key, result)

    async def _record_authorization(
        self, payment_id: str, key: str, result: ProviderResult
    ) -> PaymentView:
        """Write the bank's answer to an authorization."""
        target = PaymentState.AUTHORIZED if result.approved else PaymentState.DECLINED
        return await self._record(payment_id, target, key, provider_reference=result.reference)

    async def _record(
        self,
        payment_id: str,
        target: PaymentState,
        key: str,
        provider_reference: str | None = None,
    ) -> PaymentView:
        """Write a transition; if another request already settled it, return that."""
        try:
            return await self._ledger.transition(
                payment_id, target, key, provider_reference=provider_reference
            )
        except InvalidTransitionError:
            current = await self._ledger.get_payment(payment_id)
            if current.state in (PaymentState.AUTHORIZED, PaymentState.DECLINED):
                return current
            raise

    async def capture(
        self, payment_id: str, amount_cents: int, idempotency_key: str
    ) -> PaymentView:
        """Debit a reserved amount and post the matching ledger transaction, once per key.

        The state is checked before the bank is called: a capture the ledger
        would refuse must never reach the bank, or the bank would hold a debit
        the ledger does not know about.

        Raises:
            InvalidTransitionError: the payment cannot be captured in its state.
            IdempotencyConflictError: the key belongs to another request.
            ProviderDeclinedError: the bank refused the capture.
        """
        payment = await self._ledger.get_payment(payment_id)
        digest = request_hash(amount_cents)
        if payment.state is PaymentState.CAPTURED:
            # Either a repetition of the capture that made it, or a new one: the ledger tells.
            return await self._ledger.transition(
                payment_id, PaymentState.CAPTURED, idempotency_key, request_hash=digest
            )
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
            payment_id,
            PaymentState.CAPTURED,
            idempotency_key,
            postings=postings,
            request_hash=digest,
        )

    async def get(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        return await self._ledger.get_payment(payment_id)
