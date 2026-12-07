"""Marks and counters, in memory and in Valkey (D3, D11).

The same contract runs against both adapters; with ``VALKEY_URL`` set the
"already processed" marks of the idempotent consumer live in a real Valkey.
"""

import asyncio
import json
import os

import pytest

from paycore.bus import InMemoryBus
from paycore.consumer import IdempotentConsumer
from paycore.counters import InMemoryCounters, ValkeyCounters

pytestmark = pytest.mark.anyio

VALKEY = os.environ.get("VALKEY_URL")
needs_valkey = pytest.mark.skipif(VALKEY is None, reason="VALKEY_URL not set")


@pytest.fixture(params=["memory", pytest.param("valkey", marks=[pytest.mark.valkey, needs_valkey])])
async def counters(request: pytest.FixtureRequest):
    """One store per adapter."""
    if request.param == "memory":
        yield InMemoryCounters()
        return
    store = ValkeyCounters(VALKEY)
    yield store
    await store.close()


def _key(prefix: str) -> str:
    """A key no other test run used."""
    return f"{prefix}:{os.urandom(6).hex()}"


async def test_mark_once_is_true_only_the_first_time(counters):
    """The second ``mark_once`` of the same key answers False, and the key is seen."""
    key = _key("processed")

    assert not await counters.seen(key)
    assert await counters.mark_once(key) is True
    assert await counters.mark_once(key) is False
    assert await counters.seen(key)


async def test_fifty_concurrent_marks_have_one_winner(counters):
    """Fifty tasks mark the same key at once: exactly one of them is the first."""
    key = _key("processed")

    answers = await asyncio.gather(*(counters.mark_once(key) for _ in range(50)))

    assert answers.count(True) == 1


async def test_counter_counts_and_expires(counters):
    """A counter grows by one per call and starts again after its time to live."""
    key = _key("velocity")

    assert [await counters.incr(key, ttl_s=1) for _ in range(3)] == [1, 2, 3]
    assert await counters.get(key) == 3
    await asyncio.sleep(1.2)
    assert await counters.get(key) == 0
    assert await counters.incr(key, ttl_s=1) == 1


async def test_redelivered_events_are_applied_once(counters):
    """The broker delivers every event three times; the consumer applies each one once."""
    bus = InMemoryBus()
    events = [{"event_id": _key("evt"), "n": n} for n in range(20)]
    for _ in range(3):
        for event in events:
            await bus.publish("payments", event["event_id"], json.dumps(event).encode())
    applied: list[str] = []

    async def handler(event: dict) -> None:
        applied.append(event["event_id"])

    group = _key("group")
    consumer = IdempotentConsumer(group, bus.consumer(group, "payments"), bus, counters, handler)
    await consumer.drain()

    assert sorted(applied) == sorted(e["event_id"] for e in events)
    assert consumer.applied == 20 and consumer.skipped == 40


@pytest.mark.valkey
@needs_valkey
async def test_marks_survive_the_consumer_restart():
    """A consumer that restarts (new process, new connection) still skips what it applied."""
    bus = InMemoryBus()
    event = {"event_id": _key("evt")}
    await bus.publish("payments", event["event_id"], json.dumps(event).encode())
    group = _key("group")
    applied: list[str] = []

    async def handler(seen: dict) -> None:
        applied.append(seen["event_id"])

    first = ValkeyCounters(VALKEY)
    await IdempotentConsumer(group, bus.consumer(group, "payments"), bus, first, handler).drain()
    await first.close()

    bus.offsets.clear()  # the offset commit was lost: the broker delivers everything again
    second = ValkeyCounters(VALKEY)
    restarted = IdempotentConsumer(group, bus.consumer(group, "payments"), bus, second, handler)
    await restarted.drain()
    await second.close()

    assert applied == [event["event_id"]]
    assert restarted.skipped == 1
