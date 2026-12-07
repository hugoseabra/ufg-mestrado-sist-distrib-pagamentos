"""Integration layer: router with reserve, breaker, signed notices (D9, D14); failure 10."""

import asyncio

import pytest
from harness import TEST_API_KEY, Platform
from invariants import assert_safety

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _token(platform: Platform) -> str:
    """A card with 100."""
    platform.bank.open_account(CARD, 10_000)
    return await platform.sdk.tokenize(CARD)


async def _pay(platform: Platform, token: str, key: str, method: str = "card") -> dict:
    """Authorize through the gateway with a payment method; return the JSON answer."""
    response = await platform.gateway.post(
        "/payments",
        headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: key},
        json={"merchant_id": "rides", "card_token": token, "amount_cents": 4_000, "method": method},
    )
    return response.json()


async def _control(platform: Platform, path: str, body: dict | None = None) -> None:
    """Call a simulator control route."""
    (await platform.sdk._vault.post(path, json=body or {})).raise_for_status()


async def test_local_method_provider_down_routes_to_backup(platform: Platform):
    """Failure 10: the transfer provider is down; the reserve provider takes the payment."""
    token = await _token(platform)
    await _control(platform, "/control/providers/transfer/down")

    accepted = await _pay(platform, token, "K1", method="transfer")
    assert accepted["state"] == PaymentState.UNKNOWN  # accepted, confirmation comes later
    assert platform.router.served_by["K1"] == "transfer-backup"

    await _control(platform, "/control/transfers/K1/confirm", {"approve": True})

    payment = await platform.ledger_store.get_payment(accepted["payment_id"])
    assert payment.state is PaymentState.AUTHORIZED
    assert payment.provider_reference.startswith("transfer-backup|")
    await assert_safety(platform)


async def test_card_provider_down_routes_to_backup(platform: Platform):
    """The primary acquirer is down: the backup acquirer reserves at the same bank."""
    token = await _token(platform)
    await _control(platform, "/control/providers/bank/down")

    payment = await _pay(platform, token, "K1")

    assert payment["state"] == PaymentState.AUTHORIZED
    assert payment["provider_reference"].startswith("backup|")
    assert platform.bank.account(CARD).available_cents == 6_000


async def test_breaker_opens_and_closes(platform: Platform):
    """Failing again and again opens the breaker; after the pause and a success it closes."""
    token = await _token(platform)
    await _control(platform, "/control/providers/bank/down")
    for i in range(3):
        await _pay(platform, token, f"K{i}")
    assert (await platform.integration.get("/provider/breakers")).json()["bank"] == "open"

    await _control(platform, "/control/providers/bank/up")
    await asyncio.sleep(0.35)  # the breaker lets one call through
    await _pay(platform, token, "K-after")

    assert (await platform.integration.get("/provider/breakers")).json()["bank"] == "closed"
    assert platform.router.served_by["K-after"] == "bank"


async def test_timeout_is_never_routed_elsewhere(platform: Platform):
    """The provider took the request but did not answer: UNKNOWN, never a second provider."""
    token = await _token(platform)
    platform.bank_faults.arm_mode("authorize", "lose_reply", seconds=0.5)

    payment = await _pay(platform, token, "K1")

    assert payment["state"] == PaymentState.UNKNOWN
    assert platform.bank.account(CARD).available_cents == 6_000  # one hold, not two


async def test_duplicate_notice_has_one_effect(platform: Platform):
    """The provider sends its notice twice: one confirmation, the second is dropped."""
    token = await _token(platform)
    accepted = await _pay(platform, token, "K1", method="transfer")

    await _control(platform, "/control/transfers/K1/confirm", {"approve": True, "times": 2})

    payment = await platform.ledger_store.get_payment(accepted["payment_id"])
    assert payment.state is PaymentState.AUTHORIZED
    authorized_events = [
        e
        for e in await platform.ledger_store.pending_events()
        if e.payload["state"] == "AUTHORIZED"
    ]
    assert len(authorized_events) == 1


async def test_notice_before_the_response(platform: Platform):
    """The notice arrives while the provider's own reply is still on its way: one outcome."""
    token = await _token(platform)
    platform.bank_faults.arm_mode("transfer", "lose_reply", seconds=0.1)

    in_flight = asyncio.create_task(_pay(platform, token, "K1", method="transfer"))
    await asyncio.sleep(0.03)
    await _control(platform, "/control/transfers/K1/confirm", {"approve": True})
    answer = await in_flight

    assert answer["state"] == PaymentState.AUTHORIZED
    payment = await platform.ledger_store.get_payment(answer["payment_id"])
    assert payment.state is PaymentState.AUTHORIZED


async def test_notice_with_bad_signature_is_refused(platform: Platform):
    """A notice not signed with the shared secret is refused."""
    response = await platform.integration.post(
        "/webhooks/transfer",
        content=b'{"key": "K1", "approved": true}',
        headers={"X-Signature": "x"},
    )

    assert response.status_code == 401
