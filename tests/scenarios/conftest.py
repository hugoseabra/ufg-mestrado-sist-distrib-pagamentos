"""Fixtures of the container level: the platform must already be up (``make up``)."""

from collections.abc import AsyncIterator

import httpx
import pytest
from scenario_invariants import assert_replicas_agree, assert_safety
from stack import API_KEY, BANK_URL, GATEWAY_URL, LEDGER_DSN, Stack

from paysdk.client import PaymentsClient


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test of this level as a scenario."""
    for item in items:
        if "tests/scenarios" in str(item.fspath):
            item.add_marker(pytest.mark.scenario)


@pytest.fixture
async def stack() -> AsyncIterator[Stack]:
    """Connect to the running platform; skip clearly if it is not up."""
    async with (
        httpx.AsyncClient(base_url=GATEWAY_URL, timeout=10) as gateway,
        httpx.AsyncClient(base_url=BANK_URL, timeout=10) as bank,
    ):
        try:
            (await gateway.get("/health")).raise_for_status()
        except httpx.HTTPError:
            pytest.skip(f"platform not reachable at {GATEWAY_URL}: run `make up` first")
        yield Stack(
            sdk=PaymentsClient(gateway=gateway, vault=bank, api_key=API_KEY),
            gateway=gateway,
            bank=bank,
            ledger_dsn=LEDGER_DSN,
        )


@pytest.fixture(autouse=True)
async def invariants(stack: Stack) -> AsyncIterator[None]:
    """After every scenario: the safety invariants hold and the replicas agree."""
    yield
    await assert_safety(stack)
    await assert_replicas_agree()


@pytest.fixture
def say(request: pytest.FixtureRequest):
    """Narrate a step of the scenario in the terminal (``-s``) and in the HTML report."""

    def narrate(text: str) -> None:
        print(f"  -> {text}")

    print(f"\n[{request.node.name}]")
    return narrate
