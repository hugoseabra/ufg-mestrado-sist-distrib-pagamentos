"""Idempotent consumer with retry and dead-letter topics (D3, D12).

Reads a batch, skips every event already applied (by ``event_id``), applies
the rest and commits. A failing event goes to the retry topic with its
attempt count; past ``max_attempts`` it goes to the dead-letter topic, so one
bad message never blocks the queue.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable

from paycore.bus import ConsumerPort, EventBusPort, Record
from paycore.counters import CounterPort
from paycore.events import TOPIC_DEAD, TOPIC_RETRY

Handler = Callable[[dict], Awaitable[None]]


class RetryLaterError(Exception):
    """The handler cannot work now (the other side is unreachable): keep the message.

    The consumer stops the batch, commits what it applied before, and reads
    the same message again later. Nothing goes to the retry topic: the message
    waits in the queue as long as needed (D15).
    """


class IdempotentConsumer:
    """Applies each event at most once per group, at least once overall."""

    def __init__(
        self,
        group: str,
        source: ConsumerPort,
        bus: EventBusPort,
        processed: CounterPort,
        handler: Handler,
        max_attempts: int = 3,
        retry_backoff_s: float = 0.0,
    ) -> None:
        """Wire the consumer: where it reads, where it republishes, where it remembers."""
        self.group = group
        self._source = source
        self._bus = bus
        self._processed = processed
        self._handler = handler
        self._max_attempts = max_attempts
        self._retry_backoff_s = retry_backoff_s
        self.applied = 0
        self.skipped = 0
        self.dead = 0
        self.waiting = False

    async def poll_once(self, max_records: int = 100) -> int:
        """Process one batch; return how many records it applied."""
        records = await self._source.fetch(max_records)
        done = []
        for record in records:
            try:
                await self._process(record)
            except RetryLaterError:
                await self._source.commit(done)
                await self._source.rewind(record)
                self.waiting = True
                return 0
            done.append(record)
        await self._source.commit(done)
        self.waiting = False
        return len(done)

    async def drain(self) -> None:
        """Process until nothing is left (memory level and tests)."""
        while await self.poll_once():
            pass

    async def _process(self, record: Record) -> None:
        """Apply one record unless this group already applied its event."""
        event = json.loads(record.value)
        if record.topic == TOPIC_RETRY:
            if event.get("failed_group") != self.group:
                return  # another group's failure
            await asyncio.sleep(self._retry_backoff_s * 2 ** (event["attempt"] - 1))
        mark = f"processed:{self.group}:{event['event_id']}"
        if await self._processed.seen(mark):
            self.skipped += 1
            return
        try:
            await self._handler(event)
        except RetryLaterError:
            raise
        except Exception:  # noqa: BLE001 - any failure of the handler is retried
            await self._retry_or_bury(record.key, event)
            return
        await self._processed.mark_once(mark)
        self.applied += 1

    async def _retry_or_bury(self, key: str, event: dict) -> None:
        """Send a failed event to the retry topic, or to the dead letters after the limit."""
        event["attempt"] = event.get("attempt", 0) + 1
        topic = TOPIC_RETRY if event["attempt"] < self._max_attempts else TOPIC_DEAD
        if topic == TOPIC_DEAD:
            self.dead += 1
        event["failed_group"] = self.group
        await self._bus.publish(topic, key, json.dumps(event).encode())
