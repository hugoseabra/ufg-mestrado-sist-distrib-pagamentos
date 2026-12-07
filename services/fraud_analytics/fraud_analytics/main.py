"""Container entry point of the deep fraud analysis.

Environment: ``KAFKA_BOOTSTRAP``, ``VALKEY_URL``, ``FRAUD_VELOCITY_LIMIT``, ``FRAUD_WINDOW_S``.
"""

import os

from fraud_analytics.signals import VelocitySignals
from paycore import tracing
from paycore.consumer import IdempotentConsumer
from paycore.events import TOPIC_PAYMENTS, TOPIC_RETRY
from paycore.runner import counters_from_env, kafka_from_env, loop_app

tracing.init("fraud-analytics")

GROUP = "fraud_analytics"
_state: dict[str, object] = {}


async def _start():
    bus, source = await kafka_from_env(GROUP, TOPIC_PAYMENTS, TOPIC_RETRY)
    counters = counters_from_env()
    signals = VelocitySignals(
        counters,
        bus,
        limit=int(os.environ.get("FRAUD_VELOCITY_LIMIT", "5")),
        window_s=int(os.environ.get("FRAUD_WINDOW_S", "3600")),
    )
    consumer = IdempotentConsumer(GROUP, source, bus, counters, signals.handle)
    _state.update(bus=bus, source=source, consumer=consumer)
    return consumer.poll_once


async def _stop() -> None:
    await _state["source"].stop()  # type: ignore[attr-defined]
    await _state["bus"].stop()  # type: ignore[attr-defined]


def _stats() -> dict[str, int]:
    consumer = _state.get("consumer")
    return {k: getattr(consumer, k, 0) for k in ("applied", "skipped", "dead")}


app = loop_app(GROUP, _start, _stop, _stats)
tracing.instrument(app)
