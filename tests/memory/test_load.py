"""Zoom 5: response time follows R = S / (1 - U); more replicas lower U (D2).

Slow (about a minute): run with ``make test-load``.
"""

import itertools

import pytest

from paycore.load import SingleServer, run_load

pytestmark = [pytest.mark.anyio, pytest.mark.load]

# Mean service time: 2 ms here, the slide's 20 ms divided by 10 so the run takes about a
# minute; every response time scales by the same factor (R = S / (1 - U)).
S = 0.002


def _formula(utilization: float) -> float:
    """Mean response time of one server at ``utilization``."""
    return S / (1 - utilization)


# Near saturation the mean converges slowly: U = 0.9 needs many more requests.
@pytest.mark.parametrize(("utilization", "requests"), [(0.5, 5_000), (0.9, 20_000)])
async def test_response_time_follows_the_formula(utilization: float, requests: int):
    """Measured mean response time within 25% of S / (1 - U): 4 ms at U=0.5, 20 ms at 0.9."""
    server = SingleServer(S, seed=7)

    result = await run_load(server.serve, rate_per_s=utilization / S, requests=requests, seed=11)

    measured, expected = result.mean_s * 1000, _formula(utilization) * 1000
    print(
        f"\n  -> U = {utilization}: R medido {measured:.2f} ms, fórmula S/(1-U) = {expected:.2f} ms"
    )
    assert result.mean_s == pytest.approx(_formula(utilization), rel=0.25)


async def test_doubling_the_replicas_lowers_utilization():
    """The same arrivals over two replicas: each runs at U/2 and the response time collapses."""
    one = SingleServer(S, seed=7)
    two = [SingleServer(S, seed=8), SingleServer(S, seed=9)]
    turn = itertools.cycle(two)

    alone = await run_load(one.serve, rate_per_s=0.9 / S, requests=5_000, seed=11)
    shared = await run_load(lambda: next(turn).serve(), rate_per_s=0.9 / S, requests=5_000, seed=11)

    print(
        f"\n  -> 1 réplica a U = 0,9: R {alone.mean_s * 1000:.2f} ms;"
        f" 2 réplicas (U = 0,45 cada): R {shared.mean_s * 1000:.2f} ms"
    )
    assert shared.mean_s == pytest.approx(_formula(0.45), rel=0.25)
    assert shared.mean_s < alone.mean_s / 3
