"""Phase 4: outbox, bus and idempotent consumers (D3, D11, D12); failure 6."""

import json

import pytest
from harness import Platform
from invariants import assert_safety

from paycore.counters import velocity_key
from paycore.events import TOPIC_DEAD, TOPIC_FRAUD, TOPIC_PAYMENTS
from paycore.states import PaymentState
from publisher.relay import AFTER_PUBLISH

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _ride(platform: Platform, run: str = "") -> str:
    """Authorize 40 and capture 40; return the payment id."""
    token = await platform.sdk.tokenize(CARD)
    payment = await platform.sdk.authorize("rides", token, 4_000, key=f"K1{run}")
    await platform.sdk.capture(payment.payment_id, 4_000, key=f"K2{run}")
    return payment.payment_id


async def _mailbox(platform: Platform, payment_id: str) -> list[dict]:
    """Messages the merchant received about one payment."""
    return (await platform.sdk._vault.get("/mailbox", params={"payment_id": payment_id})).json()


async def test_every_change_is_written_to_the_outbox_with_it(platform: Platform):
    """The ledger writes one event per state change, in log order, before anyone publishes."""
    platform.bank.open_account(CARD, 10_000)
    payment_id = await _ride(platform)

    events = await platform.ledger_store.pending_events()

    assert [(e.type, e.payment_id) for e in events] == [
        ("payment.authorized", payment_id),
        ("payment.captured", payment_id),
    ]
    assert [e.seq for e in events] == [1, 2]


async def test_ride_notification_arrives(platform: Platform):
    """Slide 6, last step: the merchant is told the ride was paid."""
    platform.bank.open_account(CARD, 10_000)
    payment_id = await _ride(platform)

    await platform.drain()

    texts = [m["text"] for m in await _mailbox(platform, payment_id)]
    assert len(texts) == 2 and "capturado" in texts[1]
    assert await platform.ledger_store.pending_events() == []


async def test_duplicate_notification_is_ignored(platform: Platform):
    """Failure 6: the same event arrives twice; the merchant is told once."""
    platform.bank.open_account(CARD, 10_000)
    payment_id = await _ride(platform)
    await platform.drain()

    for record in list(platform.bus.topics[TOPIC_PAYMENTS]):  # the broker redelivers everything
        await platform.bus.publish(TOPIC_PAYMENTS, record.key, record.value)
    await platform.drain()

    assert len(await _mailbox(platform, payment_id)) == 2
    assert platform.consumers["notifications"].skipped == 2


async def test_publisher_crash_after_publish_duplicates_never_skips(platform: Platform):
    """The publisher dies after publishing and before marking: events go twice, none lost."""
    platform.bank.open_account(CARD, 10_000)
    payment_id = await _ride(platform)
    platform.relay.breakpoints.arm_name(AFTER_PUBLISH)

    with pytest.raises(Exception, match=AFTER_PUBLISH):
        await platform.relay.relay_once()
    await platform.drain()

    assert len(platform.bus.topics[TOPIC_PAYMENTS]) == 4  # published twice
    assert len(await _mailbox(platform, payment_id)) == 2  # told once


async def test_out_of_order_events_end_as_the_ledger(platform: Platform):
    """Events of one payment arriving out of order: the view ends equal to the ledger."""
    platform.bank.open_account(CARD, 10_000)
    payment_id = await _ride(platform)
    events = await platform.ledger_store.pending_events()

    for event in reversed(events):  # captured first, then authorized
        await platform.projector.handle(json.loads(event.model_dump_json()))

    [row] = await platform.projector.views.payments_of("rides")
    ledger = await platform.ledger_store.get_payment(payment_id)
    assert (row.state, row.captured_cents) == (ledger.state, ledger.captured_cents)
    assert (await platform.projector.statement("rides")).balance_cents == 4_000


async def test_message_that_always_fails_goes_to_dead_letters(platform: Platform):
    """A message the mailbox always refuses ends in the dead letters and does not block the rest."""
    platform.bank.open_account(CARD, 20_000)
    first = await _ride(platform, "a")
    second = await _ride(platform, "b")
    # The mailbox refuses the capture message of the first ride, every time it is tried.
    platform.bank_faults.arm_mode("mailbox", "drop", times=99, match=f"{first}:CAPTURED")

    await platform.drain()

    dead = [json.loads(r.value) for r in platform.bus.topics.get(TOPIC_DEAD, [])]
    assert [d["event_id"] for d in dead] == [f"{first}:CAPTURED"]
    assert len(await _mailbox(platform, first)) == 1  # the authorization message got through
    assert len(await _mailbox(platform, second)) == 2
    await assert_safety(platform)


async def test_velocity_signal_feeds_the_antifraud(platform: Platform):
    """The deep analysis counts authorizations; past the limit the antifraud declines and alerts."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    for i in range(5):
        await platform.sdk.authorize("rides", token, 1_000, key=f"V{i}")
        await platform.drain()

    assert await platform.counters.get(velocity_key(token)) == 5
    assert len(platform.bus.topics.get(TOPIC_FRAUD, [])) == 1
    blocked = await platform.sdk.authorize("rides", token, 1_000, key="V-next")
    assert blocked.state is PaymentState.DECLINED
    assert platform.orchestrator.last_fraud_reason == "velocity"


async def test_antifraud_timeout_applies_the_failure_policy(platform: Platform):
    """The antifraud does not answer in time: small amounts pass, large ones are declined."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    await platform.antifraud.post("/control/delay", json={"seconds": 0.5})

    small = await platform.sdk.authorize("rides", token, 5_000, key="S")
    large = await platform.sdk.authorize("rides", token, 50_000, key="L")

    assert small.state is PaymentState.AUTHORIZED
    assert large.state is PaymentState.DECLINED
    assert platform.orchestrator.last_fraud_reason == "antifraud_unavailable_fail_closed"
