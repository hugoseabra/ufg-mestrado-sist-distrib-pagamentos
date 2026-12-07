"""Outbox relay: reads the ledger's outbox in log order and publishes to the bus (D12).

The event is marked published only after the broker acknowledged it. A crash
in between publishes it again on the next pass: a duplicate, never a gap.
Consumers are idempotent, so a duplicate is harmless (D3).
"""

from typing import Protocol

import httpx

from paycore.bus import EventBusPort
from paycore.events import TOPIC_PAYMENTS, PaymentEvent
from paycore.faults import Breakpoints

AFTER_PUBLISH = "publisher.after_publish"


class OutboxSource(Protocol):
    """Where the relay reads events and records what it published."""

    async def pending_events(self, limit: int = 100) -> list[PaymentEvent]:
        """Events not yet published, in log order."""
        ...

    async def mark_published(self, seqs: list[int]) -> None:
        """Record that the events with ``seqs`` reached the bus."""
        ...


class HttpOutbox:
    """The ledger's outbox reached over HTTP."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the ledger."""
        self._client = client

    async def pending_events(self, limit: int = 100) -> list[PaymentEvent]:
        """Events not yet published, in log order."""
        response = await self._client.get("/outbox/pending", params={"limit": limit})
        response.raise_for_status()
        return [PaymentEvent.model_validate(item) for item in response.json()]

    async def mark_published(self, seqs: list[int]) -> None:
        """Record that the events with ``seqs`` reached the bus."""
        response = await self._client.post("/outbox/published", json={"seqs": seqs})
        response.raise_for_status()


class Relay:
    """Moves events from the outbox to the bus, keyed by payment so its events stay in order."""

    def __init__(
        self, outbox: OutboxSource, bus: EventBusPort, breakpoints: Breakpoints | None = None
    ) -> None:
        """Wire the relay to its source and destination."""
        self._outbox = outbox
        self._bus = bus
        self.breakpoints = breakpoints or Breakpoints()
        self.published = 0

    async def relay_once(self, limit: int = 100) -> int:
        """Publish one batch; return how many events it published."""
        events = await self._outbox.pending_events(limit)
        for event in events:
            await self._bus.publish(
                TOPIC_PAYMENTS, event.payment_id, event.model_dump_json().encode()
            )
            self.published += 1
        if events:
            self.breakpoints.hit(AFTER_PUBLISH)
            await self._outbox.mark_published([e.seq for e in events])
        return len(events)

    async def drain(self) -> None:
        """Publish until the outbox is empty (memory level and tests)."""
        while await self.relay_once():
            pass
