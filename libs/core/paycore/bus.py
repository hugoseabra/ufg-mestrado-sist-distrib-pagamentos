"""Event bus port and its in-memory adapter.

The memory bus keeps, per topic, an append-only list of records and, per
consumer group, the offset of the next record to read: the same contract
Kafka offers with one partition, ordered by key (D1, D3).
"""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Record:
    """One message read from a topic."""

    topic: str
    key: str
    value: bytes
    offset: int
    partition: int = 0


class EventBusPort(Protocol):
    """Publish side of the bus."""

    async def publish(self, topic: str, key: str, value: bytes) -> None:
        """Append ``value`` to ``topic`` with ``key`` (the payment, for ordering)."""
        ...


class ConsumerPort(Protocol):
    """Read side of the bus, for one consumer group."""

    async def fetch(self, max_records: int = 100) -> list[Record]:
        """Return the next records not yet committed by this group."""
        ...

    async def commit(self, records: list[Record]) -> None:
        """Mark ``records`` as processed; they are not delivered again."""
        ...

    async def rewind(self, record: Record) -> None:
        """Deliver ``record`` (and what follows it) again on the next fetch."""
        ...


@dataclass
class InMemoryBus:
    """Topics and consumer offsets kept in process memory."""

    topics: dict[str, list[Record]] = field(default_factory=dict)
    offsets: dict[tuple[str, str], int] = field(default_factory=dict)

    async def publish(self, topic: str, key: str, value: bytes) -> None:
        """Append one record to ``topic``."""
        log = self.topics.setdefault(topic, [])
        log.append(Record(topic=topic, key=key, value=value, offset=len(log)))

    def consumer(self, group: str, *topics: str) -> "InMemoryConsumer":
        """A consumer of ``topics`` for ``group``."""
        return InMemoryConsumer(self, group, topics)


@dataclass
class InMemoryConsumer:
    """Consumer group reading from an :class:`InMemoryBus`."""

    bus: InMemoryBus
    group: str
    topics: tuple[str, ...]

    async def fetch(self, max_records: int = 100) -> list[Record]:
        """Return up to ``max_records`` records after the committed offsets."""
        out: list[Record] = []
        for topic in self.topics:
            start = self.bus.offsets.get((self.group, topic), 0)
            out.extend(self.bus.topics.get(topic, [])[start : start + max_records - len(out)])
        return out

    async def rewind(self, record: Record) -> None:
        """Nothing to do: fetch always starts at the committed offset."""

    async def commit(self, records: list[Record]) -> None:
        """Advance the group's offset past ``records``."""
        for record in records:
            key = (self.group, record.topic)
            self.bus.offsets[key] = max(self.bus.offsets.get(key, 0), record.offset + 1)
