"""Zoom 5 and Zoom 6 in containers (D2, D9, D15); failure 11.

Zoom 6 needs the second region: ``make up-regions``. Zoom 5 takes a few
minutes and is marked ``load`` as well.
"""

import os
import shlex
import subprocess
import uuid

import httpx
import pytest
from stack import API_KEY, Stack, eventually

from paycore.load import run_load

pytestmark = pytest.mark.anyio

GATEWAY_B = os.environ.get("SCENARIO_GATEWAY_B", "http://localhost:8180")
BANK_B = os.environ.get("SCENARIO_BANK_B", "http://localhost:8190")
LEDGER_B = os.environ.get("SCENARIO_LEDGER_B", "http://localhost:8191")
LEDGER_A = os.environ.get("SCENARIO_LEDGER_A_URL", "")
WAN_CMD = os.environ.get(
    "SCENARIO_WAN_CMD", "docker network {action} payments_region_b region-bridge"
)
SCALE_CMD = os.environ.get(
    "SCENARIO_SCALE_CMD",
    "docker compose -f infra/compose/docker-compose.yml"
    " up -d --no-recreate --scale payments={n} payments",
)
SERVICE_S = 0.020


def _wan(action: str) -> None:
    """``disconnect`` or ``connect`` the link between regions."""
    subprocess.run(shlex.split(WAN_CMD.format(action=action)), check=True, capture_output=True)


async def _second_region_up() -> bool:
    """Whether region b answers."""
    try:
        async with httpx.AsyncClient(base_url=GATEWAY_B, timeout=2) as gateway:
            return (await gateway.get("/health")).status_code == 200
    except httpx.HTTPError:
        return False


async def _ride(gateway: httpx.AsyncClient, bank: httpx.AsyncClient, merchant: str) -> None:
    """Open a card at ``bank`` and pay 40 to ``merchant`` through ``gateway``."""
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    (
        await bank.post("/bank/accounts", json={"card_number": card, "balance_cents": 10_000})
    ).raise_for_status()
    token = (await bank.post("/vault/tokens", json={"card_number": card})).json()["card_token"]
    run = uuid.uuid4().hex
    headers = {"X-Api-Key": API_KEY}
    authorized = await gateway.post(
        "/payments",
        headers={**headers, "Idempotency-Key": f"A-{run}"},
        json={"merchant_id": merchant, "card_token": token, "amount_cents": 4_000},
    )
    authorized.raise_for_status()
    captured = await gateway.post(
        f"/payments/{authorized.json()['payment_id']}/capture",
        headers={**headers, "Idempotency-Key": f"C-{run}"},
        json={"amount_cents": 4_000},
    )
    captured.raise_for_status()


async def test_partition_between_regions(stack: Stack, say):
    """Each region serves its accounts during the cut; the transfer waits and then arrives."""
    if not await _second_region_up():
        pytest.skip("second region not running: make up-regions")
    sender = f"m-{uuid.uuid4().hex[:8]}"
    receiver = f"shop-{uuid.uuid4().hex[:8]}"
    await _ride(stack.gateway, stack.bank, sender)

    _wan("disconnect")
    say("enlace entre as regiões cortado")
    try:
        sent = await stack.gateway.post(
            "/interregion/transfers",
            headers=stack.sdk._headers(f"T-{uuid.uuid4().hex}"),
            json={
                "from_merchant": sender,
                "to_merchant": receiver,
                "to_region": "b",
                "amount_cents": 1_000,
            },
        )
        assert sent.status_code == 201
        say("transferência de 10,00 da região a para a b: aceita em a, fica na fila")
        async with (
            httpx.AsyncClient(base_url=GATEWAY_B, timeout=10) as gateway_b,
            httpx.AsyncClient(base_url=BANK_B, timeout=10) as bank_b,
        ):
            await _ride(gateway_b, bank_b, f"local-{uuid.uuid4().hex[:6]}")  # b serves its own
        await _ride(stack.gateway, stack.bank, sender)  # a serves its own
        say("durante o corte, cada região atende os pagamentos das suas contas")
        async with httpx.AsyncClient(base_url=LEDGER_B, timeout=5) as ledger_b:
            balance = await ledger_b.get(f"/accounts/merchant:{receiver}/balance")
            assert balance.json()["balance_cents"] == 0  # still waiting in the queue
        say("o destino na região b ainda não recebeu: saldo 0")
    finally:
        _wan("connect")
    say("enlace restabelecido")

    async with httpx.AsyncClient(base_url=LEDGER_B, timeout=5) as ledger_b:

        async def arrived() -> bool:
            response = await ledger_b.get(f"/accounts/merchant:{receiver}/balance")
            return response.json()["balance_cents"] == 1_000

        assert await eventually(arrived, timeout_s=60)
    say("a transferência chegou à região b: saldo 10,00, uma única vez")


async def test_payment_goes_to_the_region_of_the_account(stack: Stack, say):
    """The client calls region a; the merchant is of region b: the payment is made in b."""
    if not await _second_region_up():
        pytest.skip("second region not running: make up-regions")
    async with httpx.AsyncClient(base_url=BANK_B, timeout=10) as bank_b:
        merchant = f"b-{uuid.uuid4().hex[:8]}"
        await _ride(stack.gateway, bank_b, merchant)  # card of region b, through gateway a
    say(f"cliente chama o gateway da região a; o lojista {merchant} é da região b")
    async with httpx.AsyncClient(base_url=LEDGER_B, timeout=5) as ledger_b:
        balance = await ledger_b.get(f"/accounts/merchant:{merchant}/balance")
    assert balance.json()["balance_cents"] == 4_000
    say("o pagamento foi feito e lançado na região b: saldo 40,00 no livro-razão de b")


@pytest.mark.load
async def test_response_time_follows_the_formula(stack: Stack, say):
    """Zoom 5: R = S / (1 - U) with S = 20 ms; doubling the replicas lowers U and R.

    One replica: about 40 ms at U = 0.5 and 200 ms at U = 0.9. Two replicas at
    the same arrival rate: each at U = 0.45.
    """
    headers = {"X-Api-Key": API_KEY}

    async def work() -> None:
        (await stack.gateway.get("/work", headers=headers)).raise_for_status()

    subprocess.run(shlex.split(SCALE_CMD.format(n=1)), check=True, capture_output=True)
    try:
        half = await run_load(work, rate_per_s=0.5 / SERVICE_S, requests=1_500, seed=1)
        high = await run_load(work, rate_per_s=0.9 / SERVICE_S, requests=8_000, seed=2)
    finally:
        subprocess.run(shlex.split(SCALE_CMD.format(n=2)), check=True, capture_output=True)
    doubled = await run_load(work, rate_per_s=0.9 / SERVICE_S, requests=3_000, seed=3)
    say(f"1 réplica, U = 0,5: R medido {half.mean_s * 1000:.0f} ms (fórmula: 40 ms)")
    say(f"1 réplica, U = 0,9: R medido {high.mean_s * 1000:.0f} ms (fórmula: 200 ms)")
    say(f"2 réplicas, mesma chegada (U = 0,45 cada): R medido {doubled.mean_s * 1000:.0f} ms")

    assert half.mean_s == pytest.approx(SERVICE_S / 0.5, rel=0.35)
    assert high.mean_s == pytest.approx(SERVICE_S / 0.1, rel=0.35)
    assert doubled.mean_s < high.mean_s / 2
