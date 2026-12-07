"""PostgreSQL adapter of the ledger store.

One local transaction writes the state change, the entries and the
idempotency key together; the database itself refuses edits to ``entries``
and unbalanced transactions.
"""

import asyncio
import functools
import json
import urllib.parse
from importlib.resources import files
from typing import Self

import asyncpg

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
    LedgerUnavailableError,
    NotFoundError,
    StaleLockError,
    UnbalancedTransactionError,
)
from paycore.events import OutboxEvent
from paycore.states import PaymentState, assert_transition

_MIGRATIONS = [
    "001_init.sql",
    "002_idempotency.sql",
    "003_holds.sql",
    "004_fences.sql",
    "005_day_close.sql",
    "006_outbox_topics.sql",
]


_UNAVAILABLE = (
    OSError,
    asyncio.TimeoutError,
    asyncpg.PostgresConnectionError,
    asyncpg.InterfaceError,
    asyncpg.ReadOnlySQLTransactionError,
    asyncpg.CannotConnectNowError,
    asyncpg.AdminShutdownError,
)


def single_host_dsns(dsn: str) -> list[str]:
    """Split ``user@host1:port,host2:port/db?opts`` into one DSN per host."""
    parts = urllib.parse.urlsplit(dsn)
    userinfo, at, hosts = parts.netloc.rpartition("@")
    return [
        urllib.parse.urlunsplit(parts._replace(netloc=f"{userinfo}{at}{host}"))
        for host in hosts.split(",")
    ]


async def connect_to_primary(
    dsn: str, *, connect_timeout_s: float = 2.0, **options
) -> asyncpg.Connection:
    """Open a connection on the node that accepts writes, asking every host at once.

    The driver walks the host list in order under a single deadline. A host
    that drops packets (a network partition, not a crash) uses that whole
    deadline and hides the primary listed after it. Asking all of them
    together makes a failover cost one connection time, whatever the order.
    """
    attempts = [
        asyncio.ensure_future(asyncpg.connect(single, timeout=connect_timeout_s, **options))
        for single in single_host_dsns(dsn)
    ]
    chosen: asyncpg.Connection | None = None
    last_error: BaseException | None = None
    try:
        for finished in asyncio.as_completed(attempts):
            try:
                chosen = await finished
                break
            except (
                OSError,
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                asyncpg.InternalClientError,
            ) as error:
                last_error = error  # down, cut off, or not the primary: ask the others
    finally:
        for attempt in attempts:
            if not attempt.done():
                attempt.cancel()
            elif not attempt.cancelled() and attempt.exception() is None:
                if attempt.result() is not chosen:
                    attempt.result().terminate()
    if chosen is None:
        raise ConnectionError(f"no ledger node accepts writes: {last_error!r}")
    return chosen


def _resilient(method):
    """Turn "no primary / no confirmation" into :class:`LedgerUnavailableError`.

    The pool's connections are dropped, so the next call looks for the
    primary again through the multi-host DSN (``target_session_attrs``).
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        try:
            return await method(self, *args, **kwargs)
        except _UNAVAILABLE as error:
            await self._pool.expire_connections()
            raise LedgerUnavailableError(f"{type(error).__name__}: {error}") from error

    return wrapper


def _view(row: asyncpg.Record) -> PaymentView:
    """Build a payment view from a ``payments`` row."""
    return PaymentView(
        payment_id=row["payment_id"],
        state=PaymentState(row["state"]),
        merchant_id=row["merchant_id"],
        card_token=row["card_token"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
        provider_reference=row["provider_reference"],
        captured_cents=row["captured_cents"],
        refunded_cents=row["refunded_cents"],
        hold_expires_at=row["hold_expires_at"],
    )


class PostgresLedgerStore:
    """Ledger store backed by PostgreSQL."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Keep the connection pool; use :meth:`connect` to build one."""
        self._pool = pool

    @classmethod
    async def connect(
        cls, dsn: str, command_timeout_s: float = 5.0, connect_timeout_s: float = 2.0
    ) -> Self:
        """Open a pool on ``dsn`` and apply the pending migrations.

        ``dsn`` may list every node (``host1:port,host2:port,...``) with
        ``target_session_attrs=read-write``: each new connection looks for the
        primary on all of them at once (:func:`connect_to_primary`), giving a
        node ``connect_timeout_s`` to answer. A statement not confirmed in
        ``command_timeout_s`` (no quorum) fails.
        """
        pool = await asyncpg.create_pool(
            dsn,
            min_size=0,
            max_size=10,
            command_timeout=command_timeout_s,
            connect=functools.partial(connect_to_primary, connect_timeout_s=connect_timeout_s),
        )
        store = cls(pool)
        await store._migrate()
        return store

    async def close(self) -> None:
        """Close the connection pool."""
        await self._pool.close()

    async def _migrate(self) -> None:
        """Apply each migration once, under an advisory lock so replicas do not race."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(7101)")
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)"
            )
            applied = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
            for name in _MIGRATIONS:
                if name in applied:
                    continue
                await conn.execute(files("ledger.migrations").joinpath(name).read_text())
                await conn.execute("INSERT INTO schema_migrations VALUES ($1)", name)

    @_resilient
    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING with its key; a repeated key returns what exists.

        Two requests racing with the same key both reach the primary key of
        ``idempotency_keys``: one inserts, the other reads what the first wrote.

        Raises:
            IdempotencyConflictError: the key was used for a different request.
        """
        async with self._pool.acquire() as conn, conn.transaction():
            claimed = await conn.fetchval(
                "INSERT INTO idempotency_keys (key, transaction_id, operation, request_hash)"
                " VALUES ($1, $2, 'authorize', $3) ON CONFLICT (key) DO NOTHING RETURNING key",
                payment.idempotency_key,
                f"{payment.payment_id}:authorize",
                payment.request_hash,
            )
            if claimed is None:
                record = await conn.fetchrow(
                    "SELECT payment_id, operation, request_hash FROM idempotency_keys"
                    " WHERE key = $1",
                    payment.idempotency_key,
                )
                if (
                    record["operation"] != "authorize"
                    or record["request_hash"] != payment.request_hash
                    or record["payment_id"] is None
                ):
                    raise IdempotencyConflictError(f"key {payment.idempotency_key} already used")
                row = await conn.fetchrow(
                    "SELECT * FROM payments WHERE payment_id = $1", record["payment_id"]
                )
                return _view(row)
            row = await conn.fetchrow(
                "INSERT INTO payments (payment_id, state, merchant_id, card_token, amount_cents,"
                " currency, authorize_key) VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *",
                payment.payment_id,
                PaymentState.PENDING.value,
                payment.merchant_id,
                payment.card_token,
                payment.amount_cents,
                payment.currency,
                payment.idempotency_key,
            )
            await conn.execute(
                "UPDATE idempotency_keys SET payment_id = $2 WHERE key = $1",
                payment.idempotency_key,
                payment.payment_id,
            )
        return _view(row)

    @_resilient
    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return a payment or raise :class:`NotFoundError`."""
        row = await self._pool.fetchrow("SELECT * FROM payments WHERE payment_id = $1", payment_id)
        if row is None:
            raise NotFoundError(payment_id)
        return _view(row)

    @_resilient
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
        state and writes nothing.
        """
        _check_balanced(postings)
        operation = operation_of(target)
        transaction_id = f"{payment_id}:{operation}"
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM payments WHERE payment_id = $1 FOR UPDATE", payment_id
            )
            if row is None:
                raise NotFoundError(payment_id)
            current = PaymentState(row["state"])
            record = await conn.fetchrow(
                "SELECT payment_id, operation, request_hash FROM idempotency_keys WHERE key = $1",
                idempotency_key,
            )
            if record is not None:
                if record["payment_id"] != payment_id or record["operation"] != operation:
                    raise IdempotencyConflictError(
                        f"key {idempotency_key} belongs to another operation"
                    )
                if request_hash is not None and record["request_hash"] not in (
                    None,
                    request_hash,
                ):
                    raise IdempotencyConflictError(f"key {idempotency_key} already used")
                if current is target:
                    return _view(row)
            assert_transition(current, target)
            await _apply_fences(conn, fences)
            await _insert_entries(conn, transaction_id, postings, client_time)
            if record is None:
                await conn.execute(
                    "INSERT INTO idempotency_keys"
                    " (key, transaction_id, payment_id, operation, request_hash)"
                    " VALUES ($1, $2, $3, $4, $5)",
                    idempotency_key,
                    transaction_id,
                    payment_id,
                    operation,
                    request_hash,
                )
            updated = await conn.fetchrow(
                "UPDATE payments SET state = $2,"
                " provider_reference = COALESCE($3, provider_reference), updated_at = now(),"
                " hold_expires_at = CASE WHEN $2 = 'AUTHORIZED'"
                "   THEN COALESCE($4, hold_expires_at) ELSE hold_expires_at END,"
                " captured_cents = CASE WHEN $2 = 'CAPTURED'"
                "   THEN COALESCE($5, captured_cents) ELSE captured_cents END,"
                " refunded_cents = CASE WHEN $2 = 'REFUNDED'"
                "   THEN refunded_cents + COALESCE($5, 0) ELSE refunded_cents END"
                " WHERE payment_id = $1 RETURNING *",
                payment_id,
                target.value,
                provider_reference,
                hold_expires_at,
                amount_cents,
            )
            view = _view(updated)
            # The event is written with the change, in the same transaction (D12).
            await _emit(conn, OutboxEvent.of_payment(view))
        return view

    @_resilient
    async def entries(self) -> list[Entry]:
        """Return every entry, in log order."""
        rows = await self._pool.fetch("SELECT * FROM entries ORDER BY seq")
        return [
            Entry(
                seq=r["seq"],
                transaction_id=r["transaction_id"],
                account_id=r["account_id"],
                direction=Direction(r["direction"]),
                amount_cents=r["amount_cents"],
                client_time=r["client_time"],
            )
            for r in rows
        ]

    @_resilient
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

        ``event``, if given, is written to the outbox in the same transaction (D12).
        """
        _check_balanced(postings)
        async with self._pool.acquire() as conn, conn.transaction():
            claimed = await conn.fetchval(
                "INSERT INTO idempotency_keys (key, transaction_id, operation)"
                " VALUES ($1, $2, 'transfer') ON CONFLICT (key) DO NOTHING RETURNING key",
                idempotency_key,
                transaction_id,
            )
            if claimed is None:
                record = await conn.fetchrow(
                    "SELECT transaction_id, operation FROM idempotency_keys WHERE key = $1",
                    idempotency_key,
                )
                if record["operation"] != "transfer":
                    raise IdempotencyConflictError(f"key {idempotency_key} already used")
                return record["transaction_id"]
            await _apply_fences(conn, fences)
            if funded_account is not None:
                debit = sum(
                    p.amount_cents
                    for p in postings
                    if p.account_id == funded_account and p.direction is Direction.DEBIT
                )
                if await _balance(conn, funded_account) < debit:
                    raise InsufficientFundsError(funded_account)
            await _insert_entries(conn, transaction_id, postings, None)
            if event is not None:
                await _emit(conn, event)
        return transaction_id

    @_resilient
    async def balance(self, account_id: str) -> int:
        """Credits minus debits of one account, read from the primary."""
        async with self._pool.acquire() as conn:
            return await _balance(conn, account_id)

    @_resilient
    async def close_day(self, day: str) -> DayClose:
        """Cut the log at its newest entry; closing again returns the same cut.

        ``SHARE`` mode waits for every transaction still inserting entries, so
        no entry with a lower ``seq`` can commit after the cut.
        """
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("LOCK TABLE day_closes IN EXCLUSIVE MODE")
            row = await conn.fetchrow("SELECT * FROM day_closes WHERE day = $1", day)
            if row is None:
                await conn.execute("LOCK TABLE entries IN SHARE MODE")
                start = await conn.fetchval("SELECT COALESCE(MAX(to_seq), 0) + 1 FROM day_closes")
                cut = await conn.fetchval("SELECT COALESCE(MAX(seq), 0) FROM entries")
                row = await conn.fetchrow(
                    "INSERT INTO day_closes VALUES ($1, $2, $3) RETURNING *", day, start, cut
                )
        return DayClose(day=row["day"], from_seq=row["from_seq"], to_seq=row["to_seq"])

    @_resilient
    async def captures(self, from_seq: int, to_seq: int) -> list[CaptureRecord]:
        """Captures whose credit entry lies in the range."""
        rows = await self._pool.fetch(
            "SELECT k.key, p.payment_id, p.merchant_id, e.amount_cents, e.seq,"
            " p.provider_reference FROM entries e"
            " JOIN payments p ON e.transaction_id = p.payment_id || ':capture'"
            " JOIN idempotency_keys k ON k.payment_id = p.payment_id AND k.operation = 'capture'"
            " WHERE e.direction = 'credit' AND e.seq BETWEEN $1 AND $2 ORDER BY e.seq",
            from_seq,
            to_seq,
        )
        return [
            CaptureRecord(
                key=r["key"],
                payment_id=r["payment_id"],
                merchant_id=r["merchant_id"],
                amount_cents=r["amount_cents"],
                seq=r["seq"],
                reference=r["provider_reference"],
            )
            for r in rows
        ]

    @_resilient
    async def transactions_by_key(self) -> dict[str, str]:
        """Return the transaction recorded for each idempotency key."""
        rows = await self._pool.fetch("SELECT key, transaction_id FROM idempotency_keys")
        return {r["key"]: r["transaction_id"] for r in rows}

    @_resilient
    async def payments(self) -> list[PaymentView]:
        """Return every payment."""
        return [_view(r) for r in await self._pool.fetch("SELECT * FROM payments")]

    @_resilient
    async def pending_events(self, limit: int = 100) -> list[OutboxEvent]:
        """Unpublished events in log order: may be published twice, never skipped."""
        rows = await self._pool.fetch(
            "SELECT seq, topic, key, event FROM outbox WHERE NOT published ORDER BY seq LIMIT $1",
            limit,
        )
        return [
            OutboxEvent(
                seq=r["seq"],
                topic=r["topic"],
                key=r["key"],
                payload={**json.loads(r["event"]), "seq": r["seq"]},
            )
            for r in rows
        ]

    @_resilient
    async def mark_published(self, seqs: list[int]) -> None:
        """Record that the events with ``seqs`` reached the bus."""
        await self._pool.execute(
            "UPDATE outbox SET published = TRUE WHERE seq = ANY($1::bigint[])", seqs
        )

    @_resilient
    async def last_seq(self) -> int:
        """Position of the newest event in the log."""
        return await self._pool.fetchval("SELECT COALESCE(MAX(seq), 0) FROM outbox")

    @_resilient
    async def authorized(self, older_than_s: float) -> list[PaymentView]:
        """Return AUTHORIZED payments untouched for more than ``older_than_s``."""
        rows = await self._pool.fetch(
            "SELECT * FROM payments WHERE state = 'AUTHORIZED'"
            " AND updated_at <= now() - make_interval(secs => $1)",
            float(older_than_s),
        )
        return [_view(r) for r in rows]

    @_resilient
    async def stuck(self, older_than_s: float) -> list[StuckPayment]:
        """Return PENDING and UNKNOWN payments untouched for more than ``older_than_s``."""
        rows = await self._pool.fetch(
            "SELECT payment_id, authorize_key, state, card_token, amount_cents FROM payments"
            " WHERE state IN ('PENDING', 'UNKNOWN')"
            " AND updated_at <= now() - make_interval(secs => $1)",
            float(older_than_s),
        )
        return [
            StuckPayment(
                payment_id=r["payment_id"],
                idempotency_key=r["authorize_key"],
                state=PaymentState(r["state"]),
                card_token=r["card_token"],
                amount_cents=r["amount_cents"],
            )
            for r in rows
        ]


def _check_balanced(postings: list[Posting]) -> None:
    """Raise :class:`UnbalancedTransactionError` when debits differ from credits."""
    debits = sum(p.amount_cents for p in postings if p.direction is Direction.DEBIT)
    credits = sum(p.amount_cents for p in postings if p.direction is Direction.CREDIT)
    if debits != credits:
        raise UnbalancedTransactionError(f"debits {debits} != credits {credits}")


async def _apply_fences(conn: asyncpg.Connection, fences: dict[str, int] | None) -> None:
    """Refuse a lock token lower than the one the account saw; then store it (D8).

    The row is created first, then locked, so two writers of the same account
    compare their tokens one after the other.
    """
    for account, token in sorted((fences or {}).items()):
        await conn.execute(
            "INSERT INTO account_fences VALUES ($1, 0) ON CONFLICT (account_id) DO NOTHING",
            account,
        )
        current = await conn.fetchval(
            "SELECT fence FROM account_fences WHERE account_id = $1 FOR UPDATE", account
        )
        if token < current:
            raise StaleLockError(f"{account}: token {token} < {current}")
        await conn.execute(
            "UPDATE account_fences SET fence = $2 WHERE account_id = $1", account, token
        )


async def _insert_entries(
    conn: asyncpg.Connection,
    transaction_id: str,
    postings: list[Posting],
    client_time: float | None,
) -> None:
    """Append the postings of one transaction to the log."""
    await conn.executemany(
        "INSERT INTO entries (transaction_id, account_id, direction, amount_cents, client_time)"
        " VALUES ($1, $2, $3, $4, $5)",
        [
            (transaction_id, p.account_id, p.direction.value, p.amount_cents, client_time)
            for p in postings
        ],
    )


async def _balance(conn: asyncpg.Connection, account_id: str) -> int:
    """Credits minus debits of one account."""
    return await conn.fetchval(
        "SELECT COALESCE(SUM(CASE direction WHEN 'credit' THEN amount_cents"
        " ELSE -amount_cents END), 0) FROM entries WHERE account_id = $1",
        account_id,
    )


async def _emit(conn: asyncpg.Connection, event: OutboxEvent) -> None:
    """Write one event to the outbox inside the caller's transaction."""
    await conn.execute(
        "INSERT INTO outbox (topic, key, event) VALUES ($1, $2, $3::jsonb)",
        event.topic,
        event.key,
        json.dumps(event.payload),
    )
