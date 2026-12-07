"""In-memory ledger store.

Holds the same data the PostgreSQL schema holds (payments, entries,
idempotency keys) and enforces the same rules, so the service code above it
does not change when the adapter does.
"""

import time
from dataclasses import dataclass

from paycore.contracts import (
    CaptureRecord,
    DayClose,
    Direction,
    Entry,
    NewPayment,
    PaymentView,
    Posting,
    StuckPayment,
    operation_of,
)
from paycore.errors import (
    IdempotencyConflictError,
    InsufficientFundsError,
    NotFoundError,
    StaleLockError,
    UnbalancedTransactionError,
)
from paycore.events import OutboxEvent
from paycore.states import PaymentState, assert_transition


@dataclass(frozen=True)
class _KeyRecord:
    """What one idempotency key was used for."""

    payment_id: str
    operation: str
    request_hash: str | None


class InMemoryLedgerStore:
    """Append-only ledger kept in process memory."""

    def __init__(self) -> None:
        """Start with an empty ledger."""
        self._entries: list[Entry] = []
        self._payments: dict[str, PaymentView] = {}
        self._keys: dict[str, _KeyRecord] = {}
        self._authorize_key: dict[str, str] = {}
        self._updated_at: dict[str, float] = {}
        self._outbox: list[OutboxEvent] = []
        self._fences: dict[str, int] = {}
        self._transfers: dict[str, str] = {}
        self._days: dict[str, DayClose] = {}
        self._published: set[int] = set()

    def post_transaction(
        self, transaction_id: str, postings: list[Posting], client_time: float | None = None
    ) -> list[Entry]:
        """Append one balanced transaction and return the entries written.

        Raises:
            UnbalancedTransactionError: debits and credits differ; nothing is written.
        """
        _check_balanced(postings)
        first_seq = len(self._entries) + 1
        written = [
            Entry(
                seq=first_seq + offset,
                transaction_id=transaction_id,
                client_time=client_time,
                **posting.model_dump(),
            )
            for offset, posting in enumerate(postings)
        ]
        self._entries.extend(written)
        return written

    async def entries(self) -> list[Entry]:
        """Return every entry, in log order."""
        return list(self._entries)

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING with its key; a repeated key returns what exists.

        Raises:
            IdempotencyConflictError: the key was used for a different request.
        """
        record = self._keys.get(payment.idempotency_key)
        if record is not None:
            if record.operation != "authorize" or record.request_hash != payment.request_hash:
                raise IdempotencyConflictError(f"key {payment.idempotency_key} already used")
            return self._payments[record.payment_id]
        view = PaymentView(
            state=PaymentState.PENDING,
            **payment.model_dump(exclude={"idempotency_key", "request_hash"}),
        )
        self._payments[payment.payment_id] = view
        self._keys[payment.idempotency_key] = _KeyRecord(
            payment.payment_id, "authorize", payment.request_hash
        )
        self._authorize_key[payment.payment_id] = payment.idempotency_key
        self._updated_at[payment.payment_id] = time.monotonic()
        return view

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return a payment or raise :class:`NotFoundError`."""
        try:
            return self._payments[payment_id]
        except KeyError:
            raise NotFoundError(payment_id) from None

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None,
        postings: list[Posting],
        request_hash: str | None = None,
        amount_cents: int | None = None,
        hold_expires_at: float | None = None,
        fences: dict[str, int] | None = None,
        client_time: float | None = None,
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit.

        A transition repeated with the key that made it returns the stored
        state and writes nothing. A refused transition or an unbalanced
        transaction leaves the ledger exactly as it was.
        """
        current = await self.get_payment(payment_id)
        operation = operation_of(target)
        record = self._keys.get(idempotency_key)
        if record is not None:
            if record.payment_id != payment_id or record.operation != operation:
                raise IdempotencyConflictError(
                    f"key {idempotency_key} belongs to another operation"
                )
            if request_hash is not None and record.request_hash not in (None, request_hash):
                raise IdempotencyConflictError(f"key {idempotency_key} already used")
            if current.state is target:
                return current
        assert_transition(current.state, target)
        _check_balanced(postings)
        self._check_fences(fences)
        if postings:
            self.post_transaction(f"{payment_id}:{operation}", postings, client_time)
        if record is None:
            self._keys[idempotency_key] = _KeyRecord(payment_id, operation, request_hash)
        updated = current.model_copy(
            update={
                "state": target,
                "provider_reference": provider_reference or current.provider_reference,
                **_amounts(target, amount_cents, hold_expires_at, current),
            }
        )
        self._payments[payment_id] = updated
        self._updated_at[payment_id] = time.monotonic()
        # The event is written with the change, never after it (D12).
        self._emit(OutboxEvent.of_payment(updated))
        return updated

    def _check_fences(self, fences: dict[str, int] | None) -> None:
        """Refuse a token older than one already seen for the account; then remember it (D8)."""
        for account, token in (fences or {}).items():
            if token < self._fences.get(account, 0):
                raise StaleLockError(f"{account}: token {token} < {self._fences[account]}")
        for account, token in (fences or {}).items():
            self._fences[account] = token

    async def post_transfer(
        self,
        idempotency_key: str,
        transaction_id: str,
        postings: list[Posting],
        fences: dict[str, int] | None = None,
        funded_account: str | None = None,
        event: OutboxEvent | None = None,
    ) -> str:
        """Post a transaction outside any payment, once per key; return its id.

        ``event``, if given, is written to the outbox with the transaction (D12).
        """
        if idempotency_key in self._transfers:
            return self._transfers[idempotency_key]
        if idempotency_key in self._keys:
            raise IdempotencyConflictError(f"key {idempotency_key} already used")
        _check_balanced(postings)
        if funded_account is not None:
            debit = sum(
                p.amount_cents
                for p in postings
                if p.account_id == funded_account and p.direction is Direction.DEBIT
            )
            if await self.balance(funded_account) < debit:
                raise InsufficientFundsError(funded_account)
        self._check_fences(fences)
        self.post_transaction(transaction_id, postings)
        self._transfers[idempotency_key] = transaction_id
        if event is not None:
            self._emit(event)
        return transaction_id

    async def balance(self, account_id: str) -> int:
        """Credits minus debits of one account."""
        return sum(
            e.amount_cents if e.direction is Direction.CREDIT else -e.amount_cents
            for e in self._entries
            if e.account_id == account_id
        )

    async def close_day(self, day: str) -> DayClose:
        """Cut the log at its newest entry; closing again returns the same cut."""
        if day in self._days:
            return self._days[day]
        start = max((d.to_seq for d in self._days.values()), default=0) + 1
        cut = DayClose(day=day, from_seq=start, to_seq=len(self._entries))
        self._days[day] = cut
        return cut

    async def captures(self, from_seq: int, to_seq: int) -> list[CaptureRecord]:
        """Captures whose credit entry lies in the range."""
        keys = {r.payment_id: key for key, r in self._keys.items() if r.operation == "capture"}
        out = []
        for entry in self._entries:
            if not (from_seq <= entry.seq <= to_seq) or entry.direction is not Direction.CREDIT:
                continue
            payment_id, _, operation = entry.transaction_id.rpartition(":")
            if operation != "capture" or payment_id not in keys:
                continue
            payment = self._payments[payment_id]
            out.append(
                CaptureRecord(
                    key=keys[payment_id],
                    payment_id=payment_id,
                    merchant_id=payment.merchant_id,
                    amount_cents=entry.amount_cents,
                    seq=entry.seq,
                    reference=payment.provider_reference,
                )
            )
        return out

    async def transactions_by_key(self) -> dict[str, str]:
        """Return the transaction each idempotency key stands for."""
        return {
            **{key: f"{r.payment_id}:{r.operation}" for key, r in self._keys.items()},
            **self._transfers,
        }

    async def payments(self) -> list[PaymentView]:
        """Return every payment."""
        return list(self._payments.values())

    def _emit(self, event: OutboxEvent) -> None:
        """Write one event to the outbox, numbered in log order."""
        seq = len(self._outbox) + 1
        self._outbox.append(
            event.model_copy(update={"seq": seq, "payload": {**event.payload, "seq": seq}})
        )

    async def pending_events(self, limit: int = 100) -> list[OutboxEvent]:
        """Events not yet published, in log order."""
        return [e for e in self._outbox if e.seq not in self._published][:limit]

    async def mark_published(self, seqs: list[int]) -> None:
        """Record that the events with ``seqs`` reached the bus."""
        self._published.update(seqs)

    async def last_seq(self) -> int:
        """Position of the newest event in the log."""
        return len(self._outbox)

    async def authorized(self, older_than_s: float) -> list[PaymentView]:
        """Return AUTHORIZED payments untouched for more than ``older_than_s``."""
        now = time.monotonic()
        return [
            view
            for view in self._payments.values()
            if view.state is PaymentState.AUTHORIZED
            and now - self._updated_at[view.payment_id] >= older_than_s
        ]

    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        now = time.monotonic()
        return [
            StuckPayment(
                payment_id=view.payment_id,
                idempotency_key=self._authorize_key[view.payment_id],
                state=view.state,
                card_token=view.card_token,
                amount_cents=view.amount_cents,
            )
            for view in self._payments.values()
            if view.state in (PaymentState.PENDING, PaymentState.UNKNOWN)
            and now - self._updated_at[view.payment_id] >= older_than_s
        ]


def _amounts(
    target: PaymentState,
    amount_cents: int | None,
    hold_expires_at: float | None,
    current: PaymentView,
) -> dict[str, object]:
    """The amount fields a transition updates: hold validity, captured or refunded."""
    if target is PaymentState.AUTHORIZED and hold_expires_at is not None:
        return {"hold_expires_at": hold_expires_at}
    if target is PaymentState.CAPTURED and amount_cents is not None:
        return {"captured_cents": amount_cents}
    if target is PaymentState.REFUNDED and amount_cents is not None:
        return {"refunded_cents": current.refunded_cents + amount_cents}
    return {}


def _check_balanced(postings: list[Posting]) -> None:
    """Raise :class:`UnbalancedTransactionError` when debits differ from credits."""
    debits = sum(p.amount_cents for p in postings if p.direction is Direction.DEBIT)
    credits = sum(p.amount_cents for p in postings if p.direction is Direction.CREDIT)
    if debits != credits:
        raise UnbalancedTransactionError(f"debits {debits} != credits {credits}")
