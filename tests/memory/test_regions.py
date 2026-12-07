"""Zoom 6: two regions, a partition between them, a transfer that waits (D9, D15); failure 11."""

from contextlib import AsyncExitStack

import httpx
import pytest
from harness import Platform, build_platform

from paycore.bus import InMemoryBus
from paycore.consumer import IdempotentConsumer
from paycore.counters import InMemoryCounters
from paycore.events import TOPIC_INTERREGION
from paycore.states import PaymentState
from region_bridge.bridge import RegionBridge

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


class Wan:
    """The link between regions: a client that can be cut."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Wrap the other region's client."""
        self._client = client
        self.cut = False

    async def post(self, *args, **kwargs) -> httpx.Response:
        """POST across the link, unless it is cut."""
        if self.cut:
            raise httpx.ConnectError("no route between regions")
        return await self._client.post(*args, **kwargs)


@pytest.fixture
async def regions():
    """Region a and region b, each a whole platform, and the bridge from a to b."""
    async with AsyncExitStack() as stack:
        a = build_platform(stack, region="a")
        b = build_platform(stack, region="b")
        wan = Wan(b.payments)
        bridge = RegionBridge(a.payments, {"b": wan})
        bus: InMemoryBus = a.bus
        consumer = IdempotentConsumer(
            "region_bridge",
            bus.consumer("region_bridge", TOPIC_INTERREGION),
            bus,
            InMemoryCounters(),
            bridge.handle,
        )
        yield a, b, wan, bridge, consumer


async def _earn(platform: Platform, merchant: str, amount: int) -> None:
    """The merchant captures ``amount``: its balance in its own region."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    payment = await platform.sdk.authorize(merchant, token, amount, key=f"A-{merchant}")
    await platform.sdk.capture(payment.payment_id, amount, key=f"C-{merchant}")


async def _send(a: Platform, to_merchant: str, key: str, amount: int = 1_000) -> httpx.Response:
    """A merchant of region a sends money to a merchant of region b."""
    return await a.gateway.post(
        "/interregion/transfers",
        headers=a.sdk._headers(key),
        json={
            "from_merchant": "rides",
            "to_merchant": to_merchant,
            "to_region": "b",
            "amount_cents": amount,
        },
    )


async def test_partition_between_regions(regions):
    """Each region keeps serving its accounts; the transfer waits in the queue and then arrives."""
    a, b, wan, bridge, consumer = regions
    await _earn(a, "rides", 4_000)
    wan.cut = True

    sent = await _send(a, "shop", "T1")
    assert sent.status_code == 201
    await a.relay.drain()
    await consumer.drain()
    assert consumer.waiting and bridge.delivered == 0
    assert await a.ledger_store.balance("merchant:rides") == 3_000  # left region a
    assert await b.ledger_store.balance("merchant:shop") == 0  # not yet in region b

    # Each side still serves its own accounts during the partition.
    await _earn(b, "bakery", 2_000)
    token = await a.sdk.tokenize(CARD)
    local = await a.sdk.authorize("rides", token, 500, key="LOCAL")
    assert local.state is PaymentState.AUTHORIZED
    assert await b.ledger_store.balance("merchant:bakery") == 2_000

    wan.cut = False
    await consumer.drain()

    assert bridge.delivered == 1 and not consumer.waiting
    assert await b.ledger_store.balance("merchant:shop") == 1_000
    assert await b.ledger_store.balance("interregion:in:a") == -1_000


async def test_refused_in_the_other_region_is_compensated(regions):
    """Region b refuses the transfer: the sender in region a gets the money back."""
    a, b, wan, bridge, consumer = regions
    await _earn(a, "rides", 4_000)

    await _send(a, "closed-shop", "T2")
    await a.relay.drain()
    await consumer.drain()

    assert bridge.compensated == 1
    assert await a.ledger_store.balance("merchant:rides") == 4_000
    assert await a.ledger_store.balance("interregion:out:b") == 0


async def test_delivery_is_once_even_if_the_bridge_reads_it_twice(regions):
    """The bridge delivers with the transfer's key: a second delivery changes nothing."""
    a, b, wan, bridge, consumer = regions
    await _earn(a, "rides", 4_000)
    await _send(a, "shop", "T3")
    await a.relay.drain()
    await consumer.drain()

    transfer = a.bus.topics[TOPIC_INTERREGION][0]
    await bridge.handle(__import__("json").loads(transfer.value))  # the same message again

    assert await b.ledger_store.balance("merchant:shop") == 1_000


async def test_payment_goes_to_the_region_of_the_account(regions):
    """The client talks to region a; the merchant lives in region b: the payment is made in b."""
    a, b, wan, bridge, consumer = regions
    from gateway.api import create_app

    gateway = httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=create_app(a.payments, {"test-merchant-key"}, regions={"b": b.gateway})
        ),
        base_url="http://gateway-a",
    )
    b.bank.open_account(CARD, 10_000)
    token = await b.sdk.tokenize(CARD)

    response = await gateway.post(
        "/payments",
        headers=a.sdk._headers("K-b"),
        json={"merchant_id": "b-shop", "card_token": token, "amount_cents": 1_000},
    )
    payment_id = response.json()["payment_id"]
    captured = await gateway.post(
        f"/payments/{payment_id}/capture",
        headers=a.sdk._headers("K-b-capture"),
        json={"amount_cents": 1_000},
    )
    read = await gateway.get(f"/payments/{payment_id}", headers=a.sdk._headers(None))
    await gateway.aclose()

    assert response.status_code == 201
    assert (await b.ledger_store.get_payment(payment_id)).merchant_id == "b-shop"
    assert await a.ledger_store.payments() == []
    # Later calls name only the payment: the gateway finds it in the region that has it.
    assert captured.status_code == 200, captured.text
    assert read.json()["state"] == "CAPTURED"
    assert await b.ledger_store.balance("merchant:b-shop") == 1_000
