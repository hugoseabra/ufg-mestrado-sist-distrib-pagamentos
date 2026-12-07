"""PostgreSQL adapter of the ledger store.

One local transaction writes the state change, the entries and the
idempotency key together; the database itself refuses edits to ``entries``
and unbalanced transactions.
"""

from importlib.resources import files
from typing import Self

import asyncpg

from paycore.contracts import Direction, Entry, NewPayment, PaymentView, Posting
from paycore.errors import NotFoundError, UnbalancedTransactionError
from paycore.states import PaymentState, assert_transition

_MIGRATIONS = ["001_init.sql"]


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
    )


class PostgresLedgerStore:
    """Ledger store backed by PostgreSQL."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Keep the connection pool; use :meth:`connect` to build one."""
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> Self:
        """Open a pool on ``dsn`` and apply the pending migrations."""
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10)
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

    async def create_pending(self, payment: NewPayment) -> PaymentView:
        """Record a payment as PENDING together with its idempotency key."""
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "INSERT INTO payments VALUES ($1, $2, $3, $4, $5, $6, NULL) RETURNING *",
                payment.payment_id,
                PaymentState.PENDING.value,
                payment.merchant_id,
                payment.card_token,
                payment.amount_cents,
                payment.currency,
            )
            # Same behavior as the memory store; uniqueness per key arrives in phase 2.
            await conn.execute(
                "INSERT INTO idempotency_keys VALUES ($1, $2)"
                " ON CONFLICT (key) DO UPDATE SET transaction_id = EXCLUDED.transaction_id",
                payment.idempotency_key,
                payment.payment_id,
            )
        return _view(row)

    async def get_payment(self, payment_id: str) -> PaymentView:
        """Return a payment or raise :class:`NotFoundError`."""
        row = await self._pool.fetchrow("SELECT * FROM payments WHERE payment_id = $1", payment_id)
        if row is None:
            raise NotFoundError(payment_id)
        return _view(row)

    async def transition(
        self,
        payment_id: str,
        target: PaymentState,
        idempotency_key: str,
        provider_reference: str | None,
        postings: list[Posting],
    ) -> PaymentView:
        """Move a payment to ``target`` and append its entries as one unit."""
        debits = sum(p.amount_cents for p in postings if p.direction is Direction.DEBIT)
        credits = sum(p.amount_cents for p in postings if p.direction is Direction.CREDIT)
        if debits != credits:
            raise UnbalancedTransactionError(f"debits {debits} != credits {credits}")
        transaction_id = f"{payment_id}:{target}"
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM payments WHERE payment_id = $1 FOR UPDATE", payment_id
            )
            if row is None:
                raise NotFoundError(payment_id)
            assert_transition(PaymentState(row["state"]), target)
            await conn.executemany(
                "INSERT INTO entries (transaction_id, account_id, direction, amount_cents)"
                " VALUES ($1, $2, $3, $4)",
                [
                    (transaction_id, p.account_id, p.direction.value, p.amount_cents)
                    for p in postings
                ],
            )
            await conn.execute(
                "INSERT INTO idempotency_keys VALUES ($1, $2)"
                " ON CONFLICT (key) DO UPDATE SET transaction_id = EXCLUDED.transaction_id",
                idempotency_key,
                transaction_id,
            )
            updated = await conn.fetchrow(
                "UPDATE payments SET state = $2,"
                " provider_reference = COALESCE($3, provider_reference)"
                " WHERE payment_id = $1 RETURNING *",
                payment_id,
                target.value,
                provider_reference,
            )
        return _view(updated)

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
            )
            for r in rows
        ]

    async def transactions_by_key(self) -> dict[str, str]:
        """Return the transaction recorded for each idempotency key."""
        rows = await self._pool.fetch("SELECT key, transaction_id FROM idempotency_keys")
        return {r["key"]: r["transaction_id"] for r in rows}

    async def payments(self) -> list[PaymentView]:
        """Return every payment."""
        return [_view(r) for r in await self._pool.fetch("SELECT * FROM payments")]
