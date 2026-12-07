"""Zoom 2 and failures 7 and 9, with every service in its own container."""

import uuid

import pytest
from stack import Stack, payments_control

from paycore.states import PaymentState

pytestmark = pytest.mark.anyio


async def _authorized(stack: Stack) -> tuple[str, str, str]:
    """A fresh card with 100 and 40 reserved; returns card, run id and payment id."""
    run = uuid.uuid4().hex[:8]
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    (
        await stack.bank.post("/bank/accounts", json={"card_number": card, "balance_cents": 10_000})
    ).raise_for_status()
    token = await stack.sdk.tokenize(card)
    payment = await stack.sdk.authorize(f"rides-{run}", token, 4_000, key=f"K1-{run}")
    return card, run, payment.payment_id


async def _account(stack: Stack, card: str) -> dict:
    """The bank's view of one card."""
    return (await stack.bank.get(f"/bank/accounts/{card}")).json()


async def _expire_holds(stack: Stack) -> None:
    """Move the bank's clock past the validity of every hold."""
    ttl = (await stack.bank.get("/control/hold-ttl")).json()["seconds"]
    await stack.bank.post("/control/clock", json={"seconds": ttl + 1})


async def test_hold_reserves_without_debiting(stack: Stack, say):
    """Zoom 2: available = balance - holds; the balance is untouched."""
    card, _, _ = await _authorized(stack)

    account = await _account(stack, card)
    balance, held, free = (account[k] for k in ("balance_cents", "held_cents", "available_cents"))
    say(f"saldo {balance}, retido {held}, livre {free}")
    assert (account["balance_cents"], account["held_cents"], account["available_cents"]) == (
        10_000,
        4_000,
        6_000,
    )


async def test_hold_expires_when_app_dies(stack: Stack, say):
    """Failure 7: no capture ever comes; the hold expires and the resolver ends it EXPIRED."""
    card, _, payment_id = await _authorized(stack)
    await _expire_holds(stack)
    say("o aplicativo sumiu; o relógio do banco passou da validade da retenção")

    payments_control("POST", "/internal/resolver/run?older_than_s=0", replicas=[1])

    payment = await stack.gateway.get(f"/payments/{payment_id}", headers=stack.sdk._headers(None))
    assert payment.json()["state"] == PaymentState.EXPIRED
    assert (await _account(stack, card))["available_cents"] == 10_000
    say("o resolvedor viu a retenção vencida: EXPIRED, livre 10000 de novo")


async def test_capture_after_expiry_is_refused(stack: Stack, say):
    """Failure 9: the capture arrives late; refused, the payment EXPIRED, nothing debited."""
    card, run, payment_id = await _authorized(stack)
    await _expire_holds(stack)

    response = await stack.gateway.post(
        f"/payments/{payment_id}/capture",
        headers=stack.sdk._headers(f"K2-{run}"),
        json={"amount_cents": 4_000},
    )

    assert response.status_code == 422
    assert (await _account(stack, card))["balance_cents"] == 10_000
    say(f"captura depois da validade: {response.status_code}, nada debitado")
