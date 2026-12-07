"""Run a background loop inside a FastAPI app (publisher and consumers).

The container's process is the web server; the loop runs as a task of its
lifespan, so ``/health`` and the counters stay reachable while it works.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from paycore.bus import InMemoryBus
from paycore.counters import CounterPort, InMemoryCounters, ValkeyCounters
from paycore.kafka import KafkaBus, KafkaConsumer

log = logging.getLogger("runner")

Step = Callable[[], Awaitable[int]]


def loop_app(
    title: str,
    start: Callable[[], Awaitable[Step]],
    stop: Callable[[], Awaitable[None]],
    stats: Callable[[], dict[str, int]],
    idle_s: float = 0.2,
) -> FastAPI:
    """App whose lifespan runs ``step`` forever; ``start`` builds the step after connecting."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        step = await start()

        async def forever() -> None:
            while True:
                try:
                    if await step() == 0:
                        await asyncio.sleep(idle_s)
                except Exception:  # noqa: BLE001 - keep looping; the next pass retries
                    log.exception("%s: step failed", title)
                    await asyncio.sleep(1)

        task = asyncio.create_task(forever())
        yield
        task.cancel()
        await stop()

    app = FastAPI(title=title, lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.get("/stats")
    async def get_stats() -> dict[str, int]:
        """Counters of the loop, for the scenarios."""
        return stats()

    return app


def counters_from_env() -> CounterPort:
    """Valkey when ``VALKEY_URL`` is set, memory otherwise."""
    url = os.environ.get("VALKEY_URL")
    return ValkeyCounters(url) if url else InMemoryCounters()


async def kafka_from_env(group: str, *topics: str) -> tuple[KafkaBus, KafkaConsumer | None]:
    """Producer and (if ``topics``) consumer on ``KAFKA_BOOTSTRAP``, started."""
    servers = os.environ["KAFKA_BOOTSTRAP"]
    bus = KafkaBus(servers)
    await bus.start()
    consumer = None
    if topics:
        consumer = KafkaConsumer(servers, group, *topics)
        await consumer.start()
    return bus, consumer


__all__ = ["InMemoryBus", "counters_from_env", "kafka_from_env", "loop_app"]
