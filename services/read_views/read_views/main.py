"""Container entry point of the read views.

Environment: ``KAFKA_BOOTSTRAP``, ``VALKEY_URL``, ``VIEWS_DSN``, ``LEDGER_URL``.
"""

import os

from paycore import tracing
from paycore.consumer import IdempotentConsumer
from paycore.events import TOPIC_PAYMENTS, TOPIC_RETRY
from paycore.http import make_client
from paycore.runner import counters_from_env, kafka_from_env, loop_app
from read_views.projector import MerchantStatement, PostgresViews, Projector

tracing.init("read-views")

GROUP = "read_views"
_state: dict[str, object] = {}


async def _start():
    bus, source = await kafka_from_env(GROUP, TOPIC_PAYMENTS, TOPIC_RETRY)
    projector = Projector(await PostgresViews.connect(os.environ["VIEWS_DSN"]))
    consumer = IdempotentConsumer(GROUP, source, bus, counters_from_env(), projector.handle)
    _state.update(bus=bus, source=source, consumer=consumer, projector=projector)
    return consumer.poll_once


async def _stop() -> None:
    await _state["source"].stop()  # type: ignore[attr-defined]
    await _state["bus"].stop()  # type: ignore[attr-defined]


def _stats() -> dict[str, int]:
    consumer = _state.get("consumer")
    return {k: getattr(consumer, k, 0) for k in ("applied", "skipped", "dead")}


app = loop_app(GROUP, _start, _stop, _stats)
_ledger = make_client(os.environ.get("LEDGER_URL", "http://ledger:8000"))


@app.get("/views/merchants/{merchant_id}")
async def statement(merchant_id: str) -> MerchantStatement:
    """The merchant's statement, as the views have it now."""
    return await _state["projector"].statement(merchant_id)  # type: ignore[attr-defined]


@app.get("/views/drift")
async def drift() -> dict[str, int]:
    """How many ledger events the views have not applied yet (D11)."""
    ledger_seq = (await _ledger.get("/outbox/last-seq")).json()["seq"]
    applied = await _state["projector"].views.max_seq()  # type: ignore[attr-defined]
    return {"ledger_seq": ledger_seq, "applied_seq": applied, "drift": ledger_seq - applied}


tracing.instrument(app)
