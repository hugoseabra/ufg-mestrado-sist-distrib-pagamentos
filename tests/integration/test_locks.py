"""Lock with fencing token, in memory and in etcd (D6, D8)."""

import asyncio
import os

import pytest

from paycore.locks import EtcdLocks, InMemoryLocks, LockTimeoutError

pytestmark = pytest.mark.anyio

ETCD = os.environ.get("ETCD_ENDPOINTS")


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "etcd",
            marks=[
                pytest.mark.etcd,
                pytest.mark.skipif(ETCD is None, reason="ETCD_ENDPOINTS not set"),
            ],
        ),
    ]
)
async def locks(request: pytest.FixtureRequest):
    """One coordinator per adapter."""
    if request.param == "memory":
        yield InMemoryLocks()
        return
    coordinator = EtcdLocks(ETCD.split(","))
    yield coordinator
    await coordinator.close()


async def test_one_holder_at_a_time_and_tokens_grow(locks):
    """While one holds the lock the other waits; the second token is higher."""
    resource = f"account:{os.urandom(4).hex()}"
    first = await locks.acquire(resource, ttl_s=5)

    with pytest.raises(LockTimeoutError):
        await locks.acquire(resource, ttl_s=5, wait_s=0.2)
    await locks.release(first)
    second = await locks.acquire(resource, ttl_s=5, wait_s=1)

    assert second.token > first.token
    await locks.release(second)


async def test_waiters_are_served_one_by_one(locks):
    """Ten tasks increment a shared counter under the lock: no lost update."""
    resource = f"account:{os.urandom(4).hex()}"
    counter = {"value": 0}

    async def work() -> None:
        lease = await locks.acquire(resource, ttl_s=5, wait_s=10)
        value = counter["value"]
        await asyncio.sleep(0.01)
        counter["value"] = value + 1
        await locks.release(lease)

    await asyncio.gather(*(work() for _ in range(10)))

    assert counter["value"] == 10


async def test_expired_lease_lets_another_in_with_a_higher_token():
    """A holder that froze past its lease loses it; the next holder gets a higher token."""
    locks = InMemoryLocks()
    frozen = await locks.acquire("account:m", ttl_s=1)
    locks.advance_clock(2)

    taker = await locks.acquire("account:m", ttl_s=1, wait_s=0)

    assert taker.token > frozen.token
