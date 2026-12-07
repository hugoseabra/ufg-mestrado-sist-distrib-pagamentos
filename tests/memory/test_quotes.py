"""Locked exchange-rate quote (D17)."""

import pytest
from harness import TEST_API_KEY, Platform

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER
from paycore.states import PaymentState

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


async def _quote(platform: Platform, amount: int = 1_000) -> dict:
    """Ask the platform for a USD->BRL quote of ``amount``."""
    response = await platform.gateway.post(
        "/quotes",
        headers={API_KEY_HEADER: TEST_API_KEY},
        json={"pair": "USDBRL", "amount_cents": amount},
    )
    response.raise_for_status()
    return response.json()


async def _pay(platform: Platform, token: str, quote: dict, key: str):
    """Authorize the converted amount with the quote."""
    return await platform.gateway.post(
        "/payments",
        headers={API_KEY_HEADER: TEST_API_KEY, IDEMPOTENCY_HEADER: key},
        json={
            "merchant_id": "rides",
            "card_token": token,
            "amount_cents": quote["converted_cents"],
            "quote": quote["quote"],
        },
    )


async def test_valid_quote_is_honored_even_if_the_rate_moves(platform: Platform):
    """Within its validity the locked rate is used, whatever the market does meanwhile."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    quote = await _quote(platform)  # 10.00 USD at 5.00 -> 50.00 BRL
    await platform.sdk._vault.post("/control/fx", json={"pair": "USDBRL", "rate_micros": 6_000_000})

    response = await _pay(platform, token, quote, "K1")

    assert quote["converted_cents"] == 5_000
    assert response.json()["state"] == PaymentState.AUTHORIZED
    assert response.json()["amount_cents"] == 5_000


async def test_expired_quote_asks_for_a_new_one(platform: Platform):
    """Past its validity the quote is refused; a new quote, at the new rate, works."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    old = await _quote(platform)
    platform.orchestrator.clock_skew_s = platform.orchestrator.quote_ttl_s + 1

    refused = await _pay(platform, token, old, "K1")
    assert refused.status_code == 409 and "quote_expired" in refused.text

    await platform.sdk._vault.post("/control/fx", json={"pair": "USDBRL", "rate_micros": 6_000_000})
    new = await _quote(platform)
    accepted = await _pay(platform, token, new, "K2")
    assert accepted.json()["amount_cents"] == 6_000


async def test_quote_does_not_match_the_amount(platform: Platform):
    """A quote for one amount cannot pay another."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    quote = await _quote(platform)
    quote["converted_cents"] += 1

    response = await _pay(platform, token, quote, "K1")
    assert response.status_code == 409, response.text
