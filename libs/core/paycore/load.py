"""Load generator and a one-server queue, for Zoom 5: R = S / (1 - U) (D2).

``run_load`` sends requests with exponential gaps (Poisson arrivals) at a
chosen rate and measures each response time. ``SingleServer`` is a server
that handles one request at a time with exponential service times: an M/M/1
queue, whose mean response time is S / (1 - U), with U = rate x S.
"""

import asyncio
import random
import statistics
import time
from collections.abc import Awaitable, Callable

from pydantic import BaseModel


class LoadResult(BaseModel):
    """What one load run measured, in seconds."""

    rate_per_s: float
    requests: int
    mean_s: float
    p50_s: float
    p95_s: float


class SingleServer:
    """Serves one request at a time; each takes an exponential time of mean ``service_s``.

    First come, first served. The server books each request on its own
    timeline (start when it is free, finish after the service time) and the
    request sleeps until its finish: the event loop's wake-up delay is not
    added to the next request's service, so the queue is a faithful M/M/1.
    """

    def __init__(self, service_s: float, seed: int | None = None) -> None:
        """Create the server and its queue."""
        self.service_s = service_s
        self._random = random.Random(seed)
        self._free_at = 0.0
        self.busy_s = 0.0

    async def serve(self) -> None:
        """Wait in line, then be served."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        service = self._random.expovariate(1 / self.service_s)
        start = max(now, self._free_at)
        self._free_at = start + service
        self.busy_s += service
        await asyncio.sleep(self._free_at - now)


async def run_load(
    send: Callable[[], Awaitable[object]],
    rate_per_s: float,
    requests: int,
    seed: int | None = None,
    warmup: int = 50,
) -> LoadResult:
    """Send ``requests`` at ``rate_per_s`` (Poisson); measure response times."""
    rng = random.Random(seed)
    loop = asyncio.get_running_loop()
    times: list[float] = []

    async def one() -> None:
        start = time.perf_counter()
        await send()
        times.append(time.perf_counter() - start)

    tasks = []
    next_at = loop.time()
    for _ in range(requests + warmup):
        next_at += rng.expovariate(rate_per_s)
        delay = next_at - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(one()))
    await asyncio.gather(*tasks)
    measured = sorted(times[warmup:])
    return LoadResult(
        rate_per_s=rate_per_s,
        requests=len(measured),
        mean_s=statistics.fmean(measured),
        p50_s=measured[len(measured) // 2],
        p95_s=measured[int(len(measured) * 0.95)],
    )
