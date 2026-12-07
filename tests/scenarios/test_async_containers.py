"""Phase 4 in containers: outbox -> Kafka -> consumers; failure 6; antifraud policy."""

import json
import uuid

import httpx
import pytest
from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from stack import (
    ANTIFRAUD_URL,
    KAFKA_EXTERNAL,
    NOTIFICATIONS_URL,
    VIEWS_URL,
    Stack,
    eventually,
)

from paycore.events import TOPIC_PAYMENTS
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio


async def _ride(stack: Stack, amount: int = 4_000) -> tuple[str, str]:
    """A fresh card; authorize and capture ``amount``. Returns merchant and payment id."""
    run = uuid.uuid4().hex[:8]
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    (
        await stack.bank.post(
            "/bank/accounts", json={"card_number": card, "balance_cents": 100_000}
        )
    ).raise_for_status()
    token = await stack.sdk.tokenize(card)
    merchant = f"rides-{run}"
    payment = await stack.sdk.authorize(merchant, token, amount, key=f"K1-{run}")
    await stack.sdk.capture(payment.payment_id, amount, key=f"K2-{run}")
    return merchant, payment.payment_id


async def _messages(stack: Stack, payment_id: str) -> list[dict]:
    """What the merchant received about one payment."""
    return (await stack.bank.get("/mailbox", params={"payment_id": payment_id})).json()


async def test_ride_notification_arrives(stack: Stack, say):
    """Slide 6, last step: the merchant is told the ride was captured."""
    _, payment_id = await _ride(stack)
    say("corrida capturada; o evento foi gravado com o lançamento e vai para o Kafka")

    messages = await eventually(lambda: _two(stack, payment_id), timeout_s=30)

    assert "capturado" in messages[-1]["text"]
    say(f"o lojista recebeu {len(messages)} avisos; o último: {messages[-1]['text']!r}")


async def _two(stack: Stack, payment_id: str) -> list[dict] | None:
    """The two messages of a ride, once both arrived."""
    messages = await _messages(stack, payment_id)
    return messages if len(messages) >= 2 else None


async def test_duplicate_notification_is_ignored(stack: Stack, say):
    """Failure 6: the ride's events are published again; the merchant is still told once each."""
    _, payment_id = await _ride(stack)
    await eventually(lambda: _two(stack, payment_id), timeout_s=30)

    events = await _events_of(payment_id)
    async with httpx.AsyncClient(base_url=NOTIFICATIONS_URL) as notifications:
        # Read the counter before publishing: the consumer may skip the copies at once.
        before = (await notifications.get("/stats")).json()["skipped"]
    say(f"os {len(events)} eventos da corrida são publicados de novo no Kafka (entrega duplicada)")
    producer = AIOKafkaProducer(bootstrap_servers=KAFKA_EXTERNAL)
    await producer.start()
    try:
        for key, value in events:
            await producer.send_and_wait(TOPIC_PAYMENTS, value=value, key=key)
    finally:
        await producer.stop()

    async with httpx.AsyncClient(base_url=NOTIFICATIONS_URL) as notifications:
        await eventually(
            lambda: _skipped_at_least(notifications, before + len(events)), timeout_s=30
        )
    say("o consumidor reconheceu as repetidas pela marca no Valkey e pulou todas")
    assert len(await _messages(stack, payment_id)) == 2
    say("o lojista continua com 2 avisos: nenhum repetido")


async def _skipped_at_least(client: httpx.AsyncClient, n: int) -> bool:
    """Whether the consumer has skipped ``n`` duplicates so far."""
    return (await client.get("/stats")).json()["skipped"] >= n


async def _events_of(payment_id: str) -> list[tuple[bytes, bytes]]:
    """Read back, from Kafka, the events of one payment."""
    consumer = AIOKafkaConsumer(
        TOPIC_PAYMENTS,
        bootstrap_servers=KAFKA_EXTERNAL,
        group_id=f"scenario-{uuid.uuid4().hex}",
        auto_offset_reset="earliest",
        enable_auto_commit=False,
    )
    await consumer.start()
    found: list[tuple[bytes, bytes]] = []
    try:
        for _ in range(20):
            batches = await consumer.getmany(timeout_ms=500)
            for messages in batches.values():
                for m in messages:
                    if json.loads(m.value)["payment_id"] == payment_id:
                        found.append((m.key, m.value))
            if len(found) >= 2:
                break
    finally:
        await consumer.stop()
    return found


async def test_views_follow_the_ledger(stack: Stack, say):
    """The merchant's statement shows the captured ride once the views catch up (D11)."""
    merchant, _ = await _ride(stack)
    say("corrida de 40,00 capturada no livro-razão")

    async with httpx.AsyncClient(base_url=VIEWS_URL) as views:

        async def balance() -> int:
            return (await views.get(f"/views/merchants/{merchant}")).json()["balance_cents"]

        assert await eventually(lambda: _equals(balance, 4_000), timeout_s=30)
        drift = (await views.get("/views/drift")).json()
    say("o extrato do lojista, montado a partir dos eventos, chegou a 40,00")
    assert drift["drift"] >= 0
    say(f"atraso do extrato em relação ao livro-razão: {drift['drift']} evento(s)")


async def _equals(read, expected) -> bool:
    """Whether ``read()`` currently returns ``expected``."""
    return await read() == expected


async def test_antifraud_timeout_applies_the_failure_policy(stack: Stack, say):
    """The antifraud is slow: small amounts pass, large ones are declined."""
    run = uuid.uuid4().hex[:8]
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    await stack.bank.post("/bank/accounts", json={"card_number": card, "balance_cents": 100_000})
    token = await stack.sdk.tokenize(card)
    async with httpx.AsyncClient(base_url=ANTIFRAUD_URL) as antifraud:
        await antifraud.post("/control/delay", json={"seconds": 1})
        say("antifraude lento (1 s): o prazo estoura e vale a política de falha")
        try:
            small = await stack.sdk.authorize(f"m-{run}", token, 5_000, key=f"S-{run}")
            large = await stack.sdk.authorize(f"m-{run}", token, 50_000, key=f"L-{run}")
        finally:
            await antifraud.post("/control/delay", json={"seconds": 0})

    assert small.state is PaymentState.AUTHORIZED
    say("valor pequeno (50,00): passa sem a resposta do antifraude")
    assert large.state is PaymentState.DECLINED
    say("valor alto (500,00): recusado sem a resposta do antifraude")
