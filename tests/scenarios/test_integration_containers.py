"""Phase 6 in containers: provider reserve (failure 10), breaker, notices, reconciliation."""

import uuid

import httpx
import pytest
from stack import Stack, eventually

from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

INTEGRATION_URL = "http://localhost:8094"
RECONCILIATION_URL = "http://localhost:8095"


async def _token(stack: Stack) -> str:
    """A fresh card with 1000."""
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    opened = await stack.bank.post(
        "/bank/accounts", json={"card_number": card, "balance_cents": 100_000}
    )
    opened.raise_for_status()
    return await stack.sdk.tokenize(card)


async def _pay(stack: Stack, token: str, key: str, method: str = "card") -> httpx.Response:
    """Authorize 40 through the gateway with ``method``."""
    return await stack.gateway.post(
        "/payments",
        headers=stack.sdk._headers(key),
        json={
            "merchant_id": f"m-{key}",
            "card_token": token,
            "amount_cents": 4_000,
            "method": method,
        },
    )


async def test_local_method_provider_down_routes_to_backup(stack: Stack, say):
    """Failure 10: the transfer provider is down; the reserve provider takes and confirms it."""
    token = await _token(stack)
    key = f"T-{uuid.uuid4().hex}"
    await stack.bank.post("/control/providers/transfer/down")
    try:
        accepted = await _pay(stack, token, key, method="transfer")
    finally:
        await stack.bank.post("/control/providers/transfer/up")
    assert accepted.json()["state"] == PaymentState.UNKNOWN
    say("provedor 'transfer' fora do ar; pagamento aceito pelo reserva, aguardando o aviso")

    await stack.bank.post(f"/control/transfers/{key}/confirm", json={"approve": True, "times": 2})

    async def authorized() -> dict | None:
        payment = await stack.gateway.get(
            f"/payments/{accepted.json()['payment_id']}", headers=stack.sdk._headers(None)
        )
        body = payment.json()
        return body if body["state"] == PaymentState.AUTHORIZED else None

    payment = await eventually(authorized, timeout_s=15)
    assert payment["provider_reference"].startswith("transfer-backup|")
    provider = payment["provider_reference"].split("|")[0]
    say(f"aviso assinado chegou (duas vezes, um efeito): {payment['state']} via {provider}")


async def test_breaker_opens_when_the_card_provider_keeps_failing(stack: Stack):
    """The primary acquirer is down: the backup serves, and after 3 failures the breaker opens."""
    token = await _token(stack)
    await stack.bank.post("/control/providers/bank/down")
    try:
        for i in range(3):
            response = await _pay(stack, token, f"B{i}-{uuid.uuid4().hex}")
            assert response.json()["provider_reference"].startswith("backup|")
        async with httpx.AsyncClient(base_url=INTEGRATION_URL) as integration:
            breakers = (await integration.get("/provider/breakers")).json()
        assert breakers["bank"] == "open"
    finally:
        await stack.bank.post("/control/providers/bank/up")


async def test_three_planted_divergences_are_found(stack: Stack, say):
    """Reconciliation finds a missing row, a different amount and a foreign row."""
    token = await _token(stack)
    run = uuid.uuid4().hex[:8]
    keys = []
    for i in range(3):
        payment = await stack.sdk.authorize(f"rec-{run}", token, 4_000, key=f"RA{i}-{run}")
        await stack.sdk.capture(payment.payment_id, 4_000, key=f"RC{i}-{run}")
        keys.append(f"RC{i}-{run}")
    await stack.bank.post("/control/settlement", json={"kind": "drop", "key": keys[0]})
    await stack.bank.post(
        "/control/settlement", json={"kind": "amount", "key": keys[1], "delta_cents": -500}
    )
    await stack.bank.post(
        "/control/settlement", json={"kind": "extra", "key": f"X-{run}", "amount_cents": 700}
    )

    async with httpx.AsyncClient(base_url=RECONCILIATION_URL, timeout=60) as reconciliation:
        report = (await reconciliation.post(f"/reconciliation/day-{run}")).json()

    found = {(d["kind"], d["key"]) for d in report["divergences"]}
    for d in report["divergences"]:
        if run in d["key"]:
            say(f"divergência {d['kind']}: {d['key']} -> compensação {d['compensation']}")
    assert {("missing_there", keys[0]), ("amount", keys[1]), ("missing_here", f"X-{run}")} <= found
