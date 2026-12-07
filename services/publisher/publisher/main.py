"""Container entry point of the publisher. Environment: ``LEDGER_URL``, ``KAFKA_BOOTSTRAP``."""

import os

from paycore import tracing
from paycore.http import make_client
from paycore.runner import kafka_from_env, loop_app
from publisher.relay import HttpOutbox, Relay

tracing.init("publisher")

_state: dict[str, object] = {}


async def _start():
    bus, _ = await kafka_from_env("publisher")
    relay = Relay(HttpOutbox(make_client(os.environ["LEDGER_URL"])), bus)
    _state.update(bus=bus, relay=relay)
    return relay.relay_once


async def _stop() -> None:
    await _state["bus"].stop()  # type: ignore[attr-defined]


app = loop_app(
    "publisher",
    _start,
    _stop,
    lambda: {"published": getattr(_state.get("relay"), "published", 0)},
)
tracing.instrument(app)
