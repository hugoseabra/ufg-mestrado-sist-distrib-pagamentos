"""Zoom 1 and failures 2 and 3, with every service in its own container."""

import uuid

import pytest
from stack import Stack, payments_control

from paycore.states import PaymentState
from payments.orchestrator import payment_id_for

pytestmark = pytest.mark.anyio

AFTER_BANK_AUTHORIZE = "payments.after_bank_authorize"


async def _card(stack: Stack, balance: int = 10_000) -> tuple[str, str]:
    """Open a fresh funded card; return its number and token."""
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    response = await stack.bank.post(
        "/bank/accounts", json={"card_number": card, "balance_cents": balance}
    )
    response.raise_for_status()
    return card, await stack.sdk.tokenize(card)


async def _account(stack: Stack, card: str) -> dict:
    """The bank's view of one card."""
    return (await stack.bank.get(f"/bank/accounts/{card}")).json()


async def test_lost_reply_does_not_debit_twice(stack: Stack, say):
    """Zoom 1: the capture reply is lost at the gateway; resending K2 gets the stored result."""
    run = uuid.uuid4().hex[:8]
    card, token = await _card(stack)
    payment = await stack.sdk.authorize(f"rides-{run}", token, 4_000, key=f"K1-{run}")
    await stack.gateway.post("/internal/faults", json={"name": "gateway.drop_reply"})
    say("autorizado; o gateway vai perder a resposta da captura")

    captured = await stack.sdk.capture(payment.payment_id, 4_000, key=f"K2-{run}")

    assert captured.state is PaymentState.CAPTURED
    assert stack.sdk.attempts == 2
    attempts = stack.sdk.attempts
    say(f"o cliente reenviou com a mesma K2: {attempts} tentativas, estado {captured.state}")
    assert (await _account(stack, card))["balance_cents"] == 6_000
    say("no banco: saldo 6000, um débito só")


async def test_bank_timeout_goes_unknown_then_retry_settles(stack: Stack, say):
    """Failure 3: the bank reserves but answers late; UNKNOWN, then the same key settles once."""
    run = uuid.uuid4().hex[:8]
    card, token = await _card(stack)
    await stack.bank.post(
        "/control/faults", json={"operation": "authorize", "mode": "lose_reply", "seconds": 3}
    )

    say("o banco reserva, mas a resposta chega depois do prazo")
    first = await stack.sdk.authorize(f"rides-{run}", token, 4_000, key=f"K1-{run}")
    assert first.state is PaymentState.UNKNOWN
    say(f"sem resposta: estado {first.state}, nada presumido")

    settled = await stack.sdk.authorize(f"rides-{run}", token, 4_000, key=f"K1-{run}")

    assert settled.state is PaymentState.AUTHORIZED
    assert (await _account(stack, card))["available_cents"] == 6_000
    say(f"repetiu com a mesma chave: {settled.state}, uma retenção só (livre 6000)")


async def test_crash_after_bank_approval_is_settled_by_resolver(stack: Stack, say):
    """Failure 2: a payments replica dies between bank and ledger; the resolver finishes."""
    run = uuid.uuid4().hex[:8]
    card, token = await _card(stack)
    payments_control("POST", "/internal/faults", {"name": AFTER_BANK_AUTHORIZE})
    say("ponto de parada armado: payments cai depois de o banco aprovar")
    try:
        response = await stack.gateway.post(
            "/payments",
            headers=stack.sdk._headers(f"K1-{run}"),
            json={"merchant_id": f"rides-{run}", "card_token": token, "amount_cents": 4_000},
        )
        assert response.status_code >= 500
        assert (await _account(stack, card))["available_cents"] == 6_000
        status = response.status_code
        say(f"payments caiu ({status}); o banco reservou, o livro-razão ficou PENDING")
    finally:
        payments_control("DELETE", "/internal/faults")

    [(status, body)] = payments_control(
        "POST", "/internal/resolver/run?older_than_s=0", replicas=[1]
    )

    assert status == 200
    payment = await stack.gateway.get(
        f"/payments/{payment_id_for(f'K1-{run}')}", headers=stack.sdk._headers(None)
    )
    assert payment.json()["state"] == "AUTHORIZED"
    assert (await _account(stack, card))["available_cents"] == 6_000
    say("o resolvedor perguntou ao banco pela chave: AUTHORIZED, a mesma retenção")
