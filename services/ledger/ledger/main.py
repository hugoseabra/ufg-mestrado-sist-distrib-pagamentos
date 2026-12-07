"""Container entry point of the ledger service.

Environment: ``LEDGER_BACKEND`` (``postgres`` or ``memory``) and ``LEDGER_DSN``.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ledger.api import create_app
from ledger.memory_or_pg import open_store
from paycore import tracing

tracing.init("ledger")


class _Deferred:
    """Store stand-in until the lifespan opens the real one."""

    store: object = None

    def __getattr__(self, name: str) -> object:
        """Forward every call to the store opened at startup."""
        return getattr(self.store, name)


_store = _Deferred()


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Open the store at startup and close it at shutdown."""
    _store.store = await open_store(
        os.environ.get("LEDGER_BACKEND", "postgres"),
        os.environ.get("LEDGER_DSN"),
        float(os.environ.get("LEDGER_COMMAND_TIMEOUT_S", "5")),
    )
    yield
    if hasattr(_store.store, "close"):
        await _store.store.close()


app = create_app(_store)  # type: ignore[arg-type]
app.router.lifespan_context = _lifespan
tracing.instrument(app)
