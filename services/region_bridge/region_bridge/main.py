"""Container entry point of the bridge between regions.

Environment: ``KAFKA_BOOTSTRAP``, ``VALKEY_URL``, ``HOME_PAYMENTS_URL`` and
``REGIONS`` (JSON: region name -> payment service URL of that region).
"""

import json
import os

from paycore import tracing
from paycore.consumer import IdempotentConsumer
from paycore.events import TOPIC_INTERREGION
from paycore.http import make_client
from paycore.runner import counters_from_env, kafka_from_env, loop_app
from region_bridge.bridge import RegionBridge

tracing.init("region-bridge")

GROUP = "region_bridge"
_state: dict[str, object] = {}


async def _start():
    bus, source = await kafka_from_env(GROUP, TOPIC_INTERREGION)
    bridge = RegionBridge(
        make_client(os.environ["HOME_PAYMENTS_URL"], timeout_s=10),
        {
            name: make_client(url, timeout_s=5)
            for name, url in json.loads(os.environ["REGIONS"]).items()
        },
    )
    consumer = IdempotentConsumer(GROUP, source, bus, counters_from_env(), bridge.handle)
    _state.update(bus=bus, source=source, consumer=consumer, bridge=bridge)
    return consumer.poll_once


async def _stop() -> None:
    await _state["source"].stop()  # type: ignore[attr-defined]
    await _state["bus"].stop()  # type: ignore[attr-defined]


def _stats() -> dict[str, int]:
    bridge = _state.get("bridge")
    consumer = _state.get("consumer")
    return {
        "delivered": getattr(bridge, "delivered", 0),
        "compensated": getattr(bridge, "compensated", 0),
        "waiting": int(getattr(consumer, "waiting", False)),
    }


app = loop_app(GROUP, _start, _stop, _stats, idle_s=1.0)
tracing.instrument(app)
