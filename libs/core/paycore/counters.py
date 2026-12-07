"""Counters and "already processed" marks: derived data that may be lost (D11).

Valkey (ElastiCache on AWS) in the container profile, a dict in memory.
"""

import time
from typing import Protocol

import redis.asyncio as redis


def velocity_key(card_token: str) -> str:
    """Counter of one card's authorizations in the current window.

    Written by the deep fraud analysis, read by the synchronous antifraud.
    """
    return f"velocity:card:{card_token}"


class CounterPort(Protocol):
    """Counters with expiry and set-once marks."""

    async def incr(self, key: str, ttl_s: int) -> int:
        """Add one to ``key`` (created with ``ttl_s`` to live) and return the new value."""
        ...

    async def get(self, key: str) -> int:
        """Current value of ``key``; 0 if absent or expired."""
        ...

    async def mark_once(self, key: str) -> bool:
        """Set ``key`` if absent; ``True`` the first time, ``False`` afterwards."""
        ...

    async def seen(self, key: str) -> bool:
        """Whether ``key`` was marked."""
        ...


class InMemoryCounters:
    """Counters kept in process memory."""

    def __init__(self) -> None:
        """Start empty."""
        self._values: dict[str, tuple[int, float]] = {}
        self._marks: set[str] = set()

    async def incr(self, key: str, ttl_s: int) -> int:
        """Add one to ``key``; an expired counter starts again from zero."""
        value, expires = self._values.get(key, (0, 0.0))
        now = time.monotonic()
        if expires <= now:
            value, expires = 0, now + ttl_s
        self._values[key] = (value + 1, expires)
        return value + 1

    async def get(self, key: str) -> int:
        """Current value of ``key``; 0 if absent or expired."""
        value, expires = self._values.get(key, (0, 0.0))
        return value if expires > time.monotonic() else 0

    async def mark_once(self, key: str) -> bool:
        """Set ``key`` if absent."""
        if key in self._marks:
            return False
        self._marks.add(key)
        return True

    async def seen(self, key: str) -> bool:
        """Whether ``key`` was marked."""
        return key in self._marks


class ValkeyCounters:
    """Counters in Valkey, through the Redis protocol."""

    def __init__(self, url: str) -> None:
        """Connect lazily to ``url`` (for example ``redis://valkey:6379/0``)."""
        self._client = redis.Redis.from_url(url)

    async def incr(self, key: str, ttl_s: int) -> int:
        """Add one to ``key``; the first increment sets its expiry."""
        value = int(await self._client.incr(key))
        if value == 1:
            await self._client.expire(key, ttl_s)
        return value

    async def get(self, key: str) -> int:
        """Current value of ``key``; 0 if absent or expired."""
        value = await self._client.get(key)
        return int(value) if value is not None else 0

    async def mark_once(self, key: str) -> bool:
        """``SET key 1 NX``: only the first caller succeeds."""
        return bool(await self._client.set(key, 1, nx=True))

    async def seen(self, key: str) -> bool:
        """Whether ``key`` was marked."""
        return bool(await self._client.exists(key))

    async def close(self) -> None:
        """Close the connection."""
        await self._client.aclose()
