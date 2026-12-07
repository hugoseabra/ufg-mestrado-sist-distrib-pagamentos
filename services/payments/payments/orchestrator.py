"""Payment orchestrator.

Runs the steps of a payment in order. It keeps no state of its own: everything
that must survive goes to the ledger, so any replica can continue the work.

The idempotency key travels through every step (D4): the ledger records it
with the payment, and the bank is called with it, so repeating any request
with its key never reserves or debits twice.
"""

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from paycore.contracts import (
    AuthorizeRequest,
    Direction,
    NewPayment,
    PaymentView,
    Posting,
    ProviderResult,
)
from paycore.errors import (
    AccountClosedError,
    InvalidTransitionError,
    NotFoundError,
    ProviderDeclinedError,
)
from paycore.events import TOPIC_INTERREGION, InterregionTransfer, OutboxEvent
from paycore.faults import Breakpoints
from paycore.locks import LockPort
from paycore.ports import LedgerPort, ProviderPort
from paycore.quotes import Quote, QuoteExpiredError, QuoteInvalidError, issue, verify
from paycore.states import PaymentState, assert_transition
from payments.fraud import HttpFraud

CLEARING_ACCOUNT = "clearing:bank"
PAYOUT_ACCOUNT = "payouts:bank"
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
        fraud: HttpFraud | None = None,
        locks: LockPort | None = None,
        lock_ttl_s: float = 5.0,
    ) -> None:
        """Receive the ports the orchestrator depends on; ``fraud`` and ``locks`` are optional."""
        self._ledger = ledger
        self._provider = provider
        self._fraud = fraud
        self._locks = locks
        self._lock_ttl_s = lock_ttl_s
        self.clock_skew_s = 0.0
        self.quote_secret = "quote-secret"
        self.region = "a"
        self.quote_ttl_s = 60.0
        self.paused_after_lock_s = 0.0
        self.last_fraud_reason: str | None = None
        self.breakpoints = breakpoints or Breakpoints()

    async def authorize(self, request: AuthorizeRequest, idempotency_key: str) -> PaymentView:
        """Reserve the amount on the card, once per key.

        The payment is written as PENDING before the bank is called, so a crash
        between the two steps leaves a trace the resolver settles later. A key
        already settled returns the stored payment; one still PENDING or UNKNOWN
        asks the bank again with the same key, which cannot reserve twice.

        Raises:
            IdempotencyConflictError: the key was used with a different body.
            QuoteExpiredError: the payment carries a quote past its validity (D17).
            QuoteInvalidError: the quote is not genuine or does not match the amount.
        """
        if request.quote is not None:
            try:
                self._check_quote(request)
            except QuoteExpiredError as expired:
                # A retry of a payment made while the quote was valid still gets its answer.
                try:
                    return await self._ledger.get_payment(payment_id_for(idempotency_key))
                except NotFoundError:
                    raise expired from None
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
        if payment.state is PaymentState.PENDING and self._fraud is not None:
            verdict = await self._fraud.check(
                request.card_token, request.merchant_id, request.amount_cents
            )
            self.last_fraud_reason = verdict.reason
            if not verdict.approved:
                return await self._record(
                    payment.payment_id, PaymentState.DECLINED, idempotency_key
                )
        return await self._settle_authorization(
            payment.payment_id,
            idempotency_key,
            request.card_token,
            request.amount_cents,
            request.method,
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
        if result.reason == "pending":
            return await self._ledger.get_payment(payment_id)
        return await self._record_authorization(payment_id, key, result)

    async def _settle_authorization(
        self, payment_id: str, key: str, card_token: str, amount: int, method: str = "card"
    ) -> PaymentView:
        """Call the provider with the key and record the answer, or UNKNOWN if none came."""
        try:
            result = await self._provider.authorize(key, card_token, amount, method)
        except httpx.HTTPError:
            # No answer: the bank may or may not have reserved. Never assume either (D9).
            return await self._record(payment_id, PaymentState.UNKNOWN, key)
        self.breakpoints.hit(AFTER_BANK_AUTHORIZE)
        if result.reason == "pending":
            # Confirmed later by the provider's notice (D14): the outcome is open.
            return await self._record(payment_id, PaymentState.UNKNOWN, key)
        return await self._record_authorization(payment_id, key, result)

    async def quote(self, pair: str, amount_cents: int) -> tuple[Quote, str]:
        """Lock an exchange rate for ``quote_ttl_s`` seconds; return it and its token (D17)."""
        rate = await self._provider.fx_rate(pair)
        quote = Quote(
            pair=pair,
            rate_micros=rate,
            amount_cents=amount_cents,
            converted_cents=amount_cents * rate // 1_000_000,
            expires_at=self.client_time() + self.quote_ttl_s,
        )
        return quote, issue(quote, self.quote_secret)

    def _check_quote(self, request: AuthorizeRequest) -> None:
        """The quote must be genuine, valid and match the amount being charged."""
        quote = verify(request.quote or "", self.quote_secret, self.client_time())
        if quote.converted_cents != request.amount_cents:
            raise QuoteInvalidError("amount differs from the quote")

    async def confirm(self, key: str, result: ProviderResult) -> PaymentView:
        """A provider's notice settled the authorization sent with ``key``."""
        return await self._record_authorization(payment_id_for(key), key, result)

    async def _record_authorization(
        self, payment_id: str, key: str, result: ProviderResult
    ) -> PaymentView:
        """Write the bank's answer to an authorization."""
        target = PaymentState.AUTHORIZED if result.approved else PaymentState.DECLINED
        return await self._record(
            payment_id,
            target,
            key,
            provider_reference=result.reference,
            hold_expires_at=result.expires_at,
        )

    async def _record(
        self,
        payment_id: str,
        target: PaymentState,
        key: str,
        provider_reference: str | None = None,
        hold_expires_at: float | None = None,
    ) -> PaymentView:
        """Write a transition; if another request already settled it, return that."""
        try:
            return await self._ledger.transition(
                payment_id,
                target,
                key,
                provider_reference=provider_reference,
                hold_expires_at=hold_expires_at,
            )
        except InvalidTransitionError:
            current = await self._ledger.get_payment(payment_id)
            if current.state is not PaymentState.PENDING:
                # Another path (a retry, the provider's notice) got there first.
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
        async with self.locked(f"merchant:{payment.merchant_id}") as fences:
            return await self._capture_locked(
                payment, amount_cents, idempotency_key, digest, fences
            )

    async def _capture_locked(
        self,
        payment: PaymentView,
        amount_cents: int,
        idempotency_key: str,
        digest: str,
        fences: dict[str, int] | None,
    ) -> PaymentView:
        """The capture itself, with the merchant's lock held."""
        payment_id = payment.payment_id
        result = await self._provider.capture(
            idempotency_key, payment.provider_reference or "", amount_cents
        )
        if not result.approved:
            if result.reason == "hold_expired":
                # Failure 9: too late. The hold is gone; a new charge is needed (D18).
                await self.mark_expired(payment_id)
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
            amount_cents=amount_cents,
            fences=fences,
            client_time=self.client_time(),
        )

    async def release(self, payment_id: str, idempotency_key: str) -> PaymentView:
        """Cancel the reservation: the bank frees the hold, the payment ends RELEASED.

        Raises:
            InvalidTransitionError: the payment is not AUTHORIZED.
            ProviderDeclinedError: the bank refused (the hold is no longer active).
        """
        payment = await self._ledger.get_payment(payment_id)
        if payment.state is PaymentState.RELEASED:
            return await self._ledger.transition(payment_id, PaymentState.RELEASED, idempotency_key)
        assert_transition(payment.state, PaymentState.RELEASED)
        result = await self._provider.release(idempotency_key, payment.provider_reference or "")
        if not result.approved:
            raise ProviderDeclinedError(result.reason or "release_declined")
        return await self._ledger.transition(payment_id, PaymentState.RELEASED, idempotency_key)

    async def refund(self, payment_id: str, amount_cents: int, idempotency_key: str) -> PaymentView:
        """Give back up to the captured amount and post the reverse transaction (D9).

        Raises:
            InvalidTransitionError: not CAPTURED, or the amount is above what was captured.
            ProviderDeclinedError: the bank refused the refund.
        """
        payment = await self._ledger.get_payment(payment_id)
        digest = request_hash(amount_cents)
        if payment.state is PaymentState.REFUNDED:
            return await self._ledger.transition(
                payment_id, PaymentState.REFUNDED, idempotency_key, request_hash=digest
            )
        assert_transition(payment.state, PaymentState.REFUNDED)
        if amount_cents > payment.captured_cents:
            raise InvalidTransitionError(
                f"refund {amount_cents} is above the captured {payment.captured_cents}"
            )
        async with self.locked(f"merchant:{payment.merchant_id}") as fences:
            return await self._refund_locked(payment, amount_cents, idempotency_key, digest, fences)

    async def _refund_locked(
        self,
        payment: PaymentView,
        amount_cents: int,
        idempotency_key: str,
        digest: str,
        fences: dict[str, int] | None,
    ) -> PaymentView:
        """The refund itself, with the merchant's lock held."""
        payment_id = payment.payment_id
        result = await self._provider.refund(
            idempotency_key, payment.provider_reference or "", amount_cents
        )
        if not result.approved:
            raise ProviderDeclinedError(result.reason or "refund_declined")
        postings = [
            Posting(
                account_id=f"merchant:{payment.merchant_id}",
                direction=Direction.DEBIT,
                amount_cents=amount_cents,
            ),
            Posting(
                account_id=CLEARING_ACCOUNT, direction=Direction.CREDIT, amount_cents=amount_cents
            ),
        ]
        return await self._ledger.transition(
            payment_id,
            PaymentState.REFUNDED,
            idempotency_key,
            postings=postings,
            request_hash=digest,
            amount_cents=amount_cents,
            fences=fences,
            client_time=self.client_time(),
        )

    async def mark_expired(self, payment_id: str) -> PaymentView:
        """Record that the bank let the hold expire; the payment ends EXPIRED."""
        return await self._ledger.transition(
            payment_id, PaymentState.EXPIRED, f"{payment_id}:expire"
        )

    async def check_hold(self, payment: PaymentView) -> PaymentView:
        """Ask the bank about an AUTHORIZED payment's hold; expire it if the bank did."""
        try:
            status = await self._provider.hold_status(payment.provider_reference or "")
        except httpx.HTTPError:
            return payment
        if status == "EXPIRED":
            return await self.mark_expired(payment.payment_id)
        return payment

    @asynccontextmanager
    async def locked(self, *accounts: str) -> AsyncIterator[dict[str, int] | None]:
        """Hold the lock of every account, in a fixed order; yield their fencing tokens (D8).

        Every posting locks the accounts of the merchants it touches, so one
        merchant has one posting at a time. Clearing accounts are not locked:
        they belong to the platform and would serialize every payment.
        """
        if self._locks is None:
            yield None
            return
        leases = []
        try:
            for account in sorted(set(accounts)):
                leases.append(await self._locks.acquire(account, ttl_s=self._lock_ttl_s))
            if self.paused_after_lock_s:
                # Test control: the holder freezes (GC pause, VM stall) while holding.
                await asyncio.sleep(self.paused_after_lock_s)
            yield {lease.resource: lease.token for lease in leases}
        finally:
            for lease in leases:
                await self._locks.release(lease)

    def client_time(self) -> float:
        """This replica's idea of now, stored with entries as information only (D7, D16)."""
        return time.time() + self.clock_skew_s

    async def payout(self, merchant_id: str, amount_cents: int, idempotency_key: str) -> str:
        """Transfer part of a merchant's balance to its bank account, once per key (RF7).

        Under the merchant's lock the ledger checks the balance and posts:
        two payouts racing for the same money cannot both pass.

        Raises:
            InsufficientFundsError: the merchant's balance does not cover it.
        """
        account = f"merchant:{merchant_id}"
        postings = [
            Posting(account_id=account, direction=Direction.DEBIT, amount_cents=amount_cents),
            Posting(
                account_id=PAYOUT_ACCOUNT, direction=Direction.CREDIT, amount_cents=amount_cents
            ),
        ]
        async with self.locked(account) as fences:
            return await self._ledger.post_transfer(
                idempotency_key,
                f"payout:{idempotency_key}",
                postings,
                fences=fences,
                funded_account=account,
            )

    async def send_to_region(
        self, from_merchant: str, to_merchant: str, to_region: str, amount: int, key: str
    ) -> InterregionTransfer:
        """Move money to an account of another region (D9, D15).

        Here, in one local transaction: debit the sender into the in-transit
        account and write the event to the outbox. The bridge carries it to the
        other region through a persistent queue; under a partition it waits.
        """
        transfer = InterregionTransfer(
            event_id=f"interregion:{key}",
            key=key,
            from_region=self.region,
            to_region=to_region,
            from_merchant=from_merchant,
            to_merchant=to_merchant,
            amount_cents=amount,
        )
        sender = f"merchant:{from_merchant}"
        async with self.locked(sender) as fences:
            await self._ledger.post_transfer(
                key,
                f"interregion-out:{key}",
                [
                    Posting(account_id=sender, direction=Direction.DEBIT, amount_cents=amount),
                    Posting(
                        account_id=f"interregion:out:{to_region}",
                        direction=Direction.CREDIT,
                        amount_cents=amount,
                    ),
                ],
                fences=fences,
                funded_account=sender,
                event=OutboxEvent(
                    topic=TOPIC_INTERREGION, key=key, payload=transfer.model_dump(mode="json")
                ),
            )
        return transfer

    async def receive_from_region(self, transfer: InterregionTransfer) -> str:
        """Credit an account of this region with money sent from another, once per key.

        Raises:
            AccountClosedError: the receiving account does not accept money.
        """
        if transfer.to_merchant.startswith("closed-"):
            raise AccountClosedError(transfer.to_merchant)
        receiver = f"merchant:{transfer.to_merchant}"
        async with self.locked(receiver) as fences:
            return await self._ledger.post_transfer(
                f"in:{transfer.key}",
                f"interregion-in:{transfer.key}",
                [
                    Posting(
                        account_id=f"interregion:in:{transfer.from_region}",
                        direction=Direction.DEBIT,
                        amount_cents=transfer.amount_cents,
                    ),
                    Posting(
                        account_id=receiver,
                        direction=Direction.CREDIT,
                        amount_cents=transfer.amount_cents,
                    ),
                ],
                fences=fences,
            )

    async def compensate_region_transfer(self, transfer: InterregionTransfer) -> str:
        """The other region refused: give the money back to the sender (D9)."""
        sender = f"merchant:{transfer.from_merchant}"
        async with self.locked(sender) as fences:
            return await self._ledger.post_transfer(
                f"back:{transfer.key}",
                f"interregion-back:{transfer.key}",
                [
                    Posting(
                        account_id=f"interregion:out:{transfer.to_region}",
                        direction=Direction.DEBIT,
                        amount_cents=transfer.amount_cents,
                    ),
                    Posting(
                        account_id=sender,
                        direction=Direction.CREDIT,
                        amount_cents=transfer.amount_cents,
                    ),
                ],
                fences=fences,
            )

    async def get(self, payment_id: str) -> PaymentView:
        """Return the current state of a payment."""
        return await self._ledger.get_payment(payment_id)
