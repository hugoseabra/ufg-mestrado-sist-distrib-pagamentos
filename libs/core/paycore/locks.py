"""Per-account lock with a fencing token (D6, D8; Fig. 5.18).

A centralized coordinator, itself replicated with an elected leader: etcd in
the simulation, DynamoDB on AWS. Three messages per critical section: ask,
grant (with a lease and a token), release.

The token grows with every grant. The ledger remembers, per account, the
highest token it has seen and refuses a posting that carries a lower one:
a holder that froze, lost its lease and came back cannot write (D8). No
clock is compared between machines; the lease runs on the coordinator (D7).
"""

import asyncio
import base64
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx


class LockTimeoutError(Exception):
    """The lock could not be obtained within the wait limit."""


@dataclass(frozen=True)
class Lease:
    """A granted lock: what it protects, until when, and its fencing token."""

    resource: str
    lease_id: str
    token: int


class LockPort(Protocol):
    """Coordinator of mutual exclusion."""

    async def acquire(self, resource: str, ttl_s: float = 5.0, wait_s: float = 5.0) -> Lease:
        """Wait for ``resource`` and return its lease; raise :class:`LockTimeoutError`."""
        ...

    async def release(self, lease: Lease) -> None:
        """Give the lock back before its lease ends."""
        ...


@dataclass
class InMemoryLocks:
    """Coordinator in process memory, with a clock the tests can move."""

    _held: dict[str, tuple[Lease, float]] = field(default_factory=dict)
    _token: int = 0
    _offset_s: float = 0.0
    grants: int = 0

    def advance_clock(self, seconds: float) -> None:
        """Move the coordinator's clock: leases that end in between are gone."""
        self._offset_s += seconds

    def _now(self) -> float:
        return time.monotonic() + self._offset_s

    async def acquire(self, resource: str, ttl_s: float = 5.0, wait_s: float = 5.0) -> Lease:
        """Grant ``resource`` when free or when its lease ran out."""
        deadline = self._now() + wait_s
        while True:
            held = self._held.get(resource)
            if held is None or held[1] <= self._now():
                self._token += 1
                self.grants += 1
                lease = Lease(resource, f"lease-{self._token}", self._token)
                self._held[resource] = (lease, self._now() + ttl_s)
                return lease
            if self._now() > deadline:
                raise LockTimeoutError(resource)
            await asyncio.sleep(0.005)

    async def release(self, lease: Lease) -> None:
        """Free the resource if this lease still holds it."""
        held = self._held.get(lease.resource)
        if held is not None and held[0] == lease:
            del self._held[lease.resource]


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


class EtcdLocks:
    """Locks in etcd through its HTTP (gRPC gateway) API; no client library needed.

    The key is created only if absent (compare ``create_revision == 0``),
    attached to a lease that etcd expires by itself. The fencing token is the
    store revision at which the key was created: it only grows.
    """

    def __init__(self, endpoints: list[str], prefix: str = "/locks/") -> None:
        """Keep the members' URLs; any member answers, the leader decides."""
        self._endpoints = endpoints
        self._prefix = prefix
        self._client = httpx.AsyncClient(timeout=2.0)

    async def _call(self, path: str, body: dict) -> dict:
        """POST to the first member that answers."""
        last: Exception | None = None
        for endpoint in self._endpoints:
            try:
                response = await self._client.post(f"{endpoint}{path}", json=body)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as error:
                last = error
        raise LockTimeoutError(f"no etcd member answered: {last!r}")

    async def acquire(self, resource: str, ttl_s: float = 5.0, wait_s: float = 5.0) -> Lease:
        """Create the lock key under a fresh lease, retrying until ``wait_s``."""
        key = _b64(self._prefix + resource)
        deadline = time.monotonic() + wait_s
        while True:
            grant = await self._call("/v3/lease/grant", {"TTL": max(1, round(ttl_s))})
            lease_id = grant["ID"]
            txn = await self._call(
                "/v3/kv/txn",
                {
                    "compare": [
                        {"key": key, "result": "EQUAL", "target": "CREATE", "create_revision": "0"}
                    ],
                    "success": [
                        {"request_put": {"key": key, "value": _b64(lease_id), "lease": lease_id}}
                    ],
                },
            )
            if txn.get("succeeded"):
                return Lease(resource, lease_id, int(txn["header"]["revision"]))
            await self._call("/v3/lease/revoke", {"ID": lease_id})
            if time.monotonic() > deadline:
                raise LockTimeoutError(resource)
            await asyncio.sleep(0.02)

    async def release(self, lease: Lease) -> None:
        """Revoke the lease: etcd deletes the key with it."""
        await self._call("/v3/lease/revoke", {"ID": lease.lease_id})

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()
