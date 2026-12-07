"""Container entry point of notifications.

Environment: ``KAFKA_BOOTSTRAP``, ``VALKEY_URL``, ``MAILBOX_URL``.
"""

import os

from notifications.notifier import HttpMailbox, Notifier
from paycore import tracing
from paycore.consumer import IdempotentConsumer
from paycore.events import TOPIC_PAYMENTS, TOPIC_RETRY
from paycore.http import make_client
from paycore.runner import counters_from_env, kafka_from_env, loop_app

tracing.init("notifications")

GROUP = "notifications"
_state: dict[str, object] = {}


async def _start():
    bus, source = await kafka_from_env(GROUP, TOPIC_PAYMENTS, TOPIC_RETRY)
    consumer = IdempotentConsumer(
        GROUP,
        source,
        bus,
        counters_from_env(),
        Notifier(HttpMailbox(make_client(os.environ["MAILBOX_URL"]))).handle,
        retry_backoff_s=float(os.environ.get("RETRY_BACKOFF_S", "0.5")),
    )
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
