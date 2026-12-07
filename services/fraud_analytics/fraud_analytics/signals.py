"""Deep fraud analysis: velocity signals computed from the event stream (D11).

Counts authorizations per card in a sliding window kept in Valkey. The
synchronous antifraud reads those counters; they may lag behind the ledger,
which is acceptable for a signal. Crossing the limit publishes an alert.
"""

import json

from paycore.bus import EventBusPort
from paycore.counters import CounterPort, velocity_key
from paycore.events import TOPIC_FRAUD, FraudAlert


class VelocitySignals:
    """Keeps the per-card counters and raises alerts."""

    def __init__(
        self, counters: CounterPort, bus: EventBusPort, limit: int = 5, window_s: int = 3600
    ) -> None:
        """Configure the limit of authorizations per card within ``window_s``."""
        self._counters = counters
        self._bus = bus
        self._limit = limit
        self._window_s = window_s

    async def handle(self, event: dict) -> None:
        """Count authorizations; alert once when a card crosses the limit."""
        if event["type"] != "payment.authorized":
            return
        count = await self._counters.incr(velocity_key(event["card_token"]), self._window_s)
        if count == self._limit:
            alert = FraudAlert(
                alert_id=f"velocity:{event['card_token']}:{event['event_id']}",
                card_token=event["card_token"],
                count=count,
                window_s=self._window_s,
            )
            await self._bus.publish(
                TOPIC_FRAUD, event["card_token"], alert.model_dump_json().encode()
            )


def decode(value: bytes) -> dict:
    """Parse one bus record."""
    return json.loads(value)
