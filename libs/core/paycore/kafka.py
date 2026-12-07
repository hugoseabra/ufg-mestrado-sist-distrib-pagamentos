"""Kafka adapters of the bus ports (Amazon MSK on AWS, a container locally)."""

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

from paycore.bus import Record


class KafkaBus:
    """Publisher: one producer that waits for the broker's acknowledgement."""

    def __init__(self, bootstrap_servers: str) -> None:
        """Prepare a producer for ``bootstrap_servers``; call :meth:`start` before use."""
        self._producer = AIOKafkaProducer(bootstrap_servers=bootstrap_servers, acks="all")

    async def start(self) -> None:
        """Connect to the brokers."""
        await self._producer.start()

    async def stop(self) -> None:
        """Flush and disconnect."""
        await self._producer.stop()

    async def publish(self, topic: str, key: str, value: bytes) -> None:
        """Append ``value`` to ``topic``; the key keeps one payment's events in order."""
        await self._producer.send_and_wait(topic, value=value, key=key.encode())


class KafkaConsumer:
    """Consumer group with manual commit: at least once, never skipping (D3)."""

    def __init__(self, bootstrap_servers: str, group: str, *topics: str) -> None:
        """Prepare a consumer of ``topics`` in ``group``; call :meth:`start` before use."""
        self._consumer = AIOKafkaConsumer(
            *topics,
            bootstrap_servers=bootstrap_servers,
            group_id=group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )

    async def start(self) -> None:
        """Join the group."""
        await self._consumer.start()

    async def stop(self) -> None:
        """Leave the group."""
        await self._consumer.stop()

    async def fetch(self, max_records: int = 100) -> list[Record]:
        """Return the next batch, waiting up to half a second for it."""
        batches = await self._consumer.getmany(timeout_ms=500, max_records=max_records)
        return [
            Record(
                topic=m.topic,
                key=(m.key or b"").decode(),
                value=m.value,
                offset=m.offset,
                partition=m.partition,
            )
            for messages in batches.values()
            for m in messages
        ]

    async def rewind(self, record: Record) -> None:
        """Move the position back to ``record``: it is fetched again next time."""
        self._consumer.seek(TopicPartition(record.topic, record.partition), record.offset)

    async def commit(self, records: list[Record]) -> None:
        """Commit, per partition, the offset after the last processed record."""
        offsets: dict[TopicPartition, int] = {}
        for record in records:
            tp = TopicPartition(record.topic, record.partition)
            offsets[tp] = max(offsets.get(tp, 0), record.offset + 1)
        if offsets:
            await self._consumer.commit(offsets)
