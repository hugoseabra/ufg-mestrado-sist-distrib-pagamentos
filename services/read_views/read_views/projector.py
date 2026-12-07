"""Read views: the merchant's statement and dashboard, projected from events (D11).

Each payment keeps the state of the newest event applied to it, by ``seq``.
An older or repeated event is ignored, so events arriving out of order end
in the same view as the ledger. The drift is how far behind the ledger the
newest applied event is.
"""

import json
from importlib.resources import files
from typing import Protocol, Self

import asyncpg
from pydantic import BaseModel


class PaymentRow(BaseModel):
    """One payment as the views see it."""

    payment_id: str
    merchant_id: str
    state: str
    amount_cents: int
    captured_cents: int
    refunded_cents: int
    last_seq: int


class MerchantStatement(BaseModel):
    """What the merchant's dashboard shows."""

    merchant_id: str
    balance_cents: int
    payments: list[PaymentRow]


class ViewsStore(Protocol):
    """Storage of the views."""

    async def upsert_if_newer(self, row: PaymentRow) -> bool:
        """Write ``row`` unless a newer event for the payment was applied; True if written."""
        ...

    async def payments_of(self, merchant_id: str) -> list[PaymentRow]:
        """Every payment of one merchant."""
        ...

    async def max_seq(self) -> int:
        """Newest event applied."""
        ...


class InMemoryViews:
    """Views kept in process memory."""

    def __init__(self) -> None:
        """Start empty."""
        self.rows: dict[str, PaymentRow] = {}

    async def upsert_if_newer(self, row: PaymentRow) -> bool:
        """Keep the row with the highest ``seq``."""
        current = self.rows.get(row.payment_id)
        if current is not None and current.last_seq >= row.last_seq:
            return False
        self.rows[row.payment_id] = row
        return True

    async def payments_of(self, merchant_id: str) -> list[PaymentRow]:
        """Every payment of one merchant."""
        return [r for r in self.rows.values() if r.merchant_id == merchant_id]

    async def max_seq(self) -> int:
        """Newest event applied."""
        return max((r.last_seq for r in self.rows.values()), default=0)


class PostgresViews:
    """Views in their own PostgreSQL, separate from the ledger's."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Keep the pool; use :meth:`connect`."""
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> Self:
        """Open a pool and create the tables."""
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
        await pool.execute(files("read_views.migrations").joinpath("001_views.sql").read_text())
        return cls(pool)

    async def upsert_if_newer(self, row: PaymentRow) -> bool:
        """Insert, or update only when the incoming ``seq`` is newer."""
        written = await self._pool.fetchval(
            "INSERT INTO payment_views VALUES ($1, $2, $3, $4, $5, $6, $7)"
            " ON CONFLICT (payment_id) DO UPDATE SET state = EXCLUDED.state,"
            " captured_cents = EXCLUDED.captured_cents,"
            " refunded_cents = EXCLUDED.refunded_cents, last_seq = EXCLUDED.last_seq"
            " WHERE payment_views.last_seq < EXCLUDED.last_seq RETURNING 1",
            *row.model_dump().values(),
        )
        return written is not None

    async def payments_of(self, merchant_id: str) -> list[PaymentRow]:
        """Every payment of one merchant."""
        rows = await self._pool.fetch(
            "SELECT * FROM payment_views WHERE merchant_id = $1 ORDER BY last_seq", merchant_id
        )
        return [PaymentRow(**dict(r)) for r in rows]

    async def max_seq(self) -> int:
        """Newest event applied."""
        return await self._pool.fetchval("SELECT COALESCE(MAX(last_seq), 0) FROM payment_views")

    async def close(self) -> None:
        """Close the pool."""
        await self._pool.close()


class Projector:
    """Applies payment events to the views."""

    def __init__(self, views: ViewsStore) -> None:
        """Keep the store."""
        self.views = views

    async def handle(self, event: dict) -> None:
        """Apply one event; older than what the view holds means ignored."""
        await self.views.upsert_if_newer(
            PaymentRow(
                payment_id=event["payment_id"],
                merchant_id=event["merchant_id"],
                state=event["state"],
                amount_cents=event["amount_cents"],
                captured_cents=event["captured_cents"],
                refunded_cents=event["refunded_cents"],
                last_seq=event["seq"],
            )
        )

    async def statement(self, merchant_id: str) -> MerchantStatement:
        """The merchant's balance (captured minus refunded) and payments."""
        payments = await self.views.payments_of(merchant_id)
        return MerchantStatement(
            merchant_id=merchant_id,
            balance_cents=sum(p.captured_cents - p.refunded_cents for p in payments),
            payments=payments,
        )


def decode(value: bytes) -> dict:
    """Parse one bus record."""
    return json.loads(value)
