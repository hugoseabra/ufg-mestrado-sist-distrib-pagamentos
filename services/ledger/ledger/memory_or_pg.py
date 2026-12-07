"""Pick the ledger store adapter for the current profile."""

from ledger.ports import LedgerStore
from ledger.postgres import PostgresLedgerStore
from ledger.store import InMemoryLedgerStore


async def open_store(
    backend: str, dsn: str | None = None, command_timeout_s: float = 5.0
) -> LedgerStore:
    """Return the ``memory`` or ``postgres`` store; ``postgres`` needs ``dsn``."""
    if backend == "memory":
        return InMemoryLedgerStore()
    if backend == "postgres":
        if not dsn:
            raise ValueError("the postgres ledger needs a DSN")
        return await PostgresLedgerStore.connect(dsn, command_timeout_s)
    raise ValueError(f"unknown ledger backend {backend!r}")
