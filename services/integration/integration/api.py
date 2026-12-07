"""HTTP interface of the integration layer (D9, D14).

The payment service sees one provider: this one. Behind it, the router picks
the real provider per payment method, with reserves and breakers. Notices
from providers arrive at ``/webhooks/{provider}``: the signature is checked,
a repeated notice is dropped, and the outcome is passed to the payment service.
"""

import hashlib
import hmac
import json
import os

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, PositiveInt

from integration.providers import ProviderUnavailableError
from integration.router import AllProvidersDownError, ProviderRouter
from paycore.contracts import IDEMPOTENCY_HEADER, ProviderResult
from paycore.counters import CounterPort

SIGNATURE_HEADER = "X-Signature"


class Authorization(BaseModel):
    """Request to authorize through the method's providers."""

    card_token: str
    amount_cents: PositiveInt
    method: str = "card"


class Movement(BaseModel):
    """Capture or refund of an amount of a held reference."""

    hold_id: str
    amount_cents: PositiveInt


class Release(BaseModel):
    """Cancel the hold of a reference."""

    hold_id: str


def create_app(
    router: ProviderRouter,
    simulator: httpx.AsyncClient,
    payments: httpx.AsyncClient,
    seen: CounterPort,
    webhook_secret: str,
) -> FastAPI:
    """Build the integration application."""
    app = FastAPI(title="integration")

    async def unavailable(call):
        try:
            return await call
        except (ProviderUnavailableError, AllProvidersDownError) as error:
            raise HTTPException(status_code=503, detail=f"provider unavailable: {error}") from error

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/provider/authorizations")
    async def authorize(
        request: Authorization, key: str = Header(alias=IDEMPOTENCY_HEADER)
    ) -> ProviderResult:
        """Authorize through the first available provider of the method."""
        return await unavailable(
            router.authorize(request.method, key, request.card_token, request.amount_cents)
        )

    @app.post("/provider/captures")
    async def capture(
        request: Movement, key: str = Header(alias=IDEMPOTENCY_HEADER)
    ) -> ProviderResult:
        """Capture at the provider that holds the reference."""
        return await unavailable(router.capture(key, request.hold_id, request.amount_cents))

    @app.post("/provider/releases")
    async def release(
        request: Release, key: str = Header(alias=IDEMPOTENCY_HEADER)
    ) -> ProviderResult:
        """Release at the provider that holds the reference."""
        return await unavailable(router.release(key, request.hold_id))

    @app.post("/provider/refunds")
    async def refund(
        request: Movement, key: str = Header(alias=IDEMPOTENCY_HEADER)
    ) -> ProviderResult:
        """Refund at the provider that holds the reference."""
        return await unavailable(router.refund(key, request.hold_id, request.amount_cents))

    @app.get("/provider/holds/{reference}")
    async def hold(reference: str) -> dict[str, str]:
        """Status of a hold at its provider."""
        return {"status": await unavailable(router.hold_status(reference))}

    @app.get("/provider/operations/{key}")
    async def lookup(key: str) -> ProviderResult:
        """What ``key`` produced at whichever provider received it."""
        try:
            result = await router.lookup(key)
        except httpx.HTTPError as error:
            raise HTTPException(status_code=503, detail="a provider could not be asked") from error
        if result is None:
            raise HTTPException(status_code=404, detail=f"no provider received {key}")
        return result

    @app.get("/provider/breakers")
    async def breakers() -> dict[str, str]:
        """State of each provider's breaker."""
        return {name: breaker.state.value for name, breaker in router.breakers.items()}

    @app.get("/provider/settlement")
    async def settlement() -> list[dict]:
        """The providers' settlement report for the day."""
        response = await simulator.get("/settlement")
        response.raise_for_status()
        return response.json()

    @app.get("/provider/fx")
    async def fx(pair: str) -> dict[str, object]:
        """Current exchange rate of ``pair``."""
        response = await simulator.get("/fx/rate", params={"pair": pair})
        response.raise_for_status()
        return response.json()

    @app.post("/webhooks/{provider}")
    async def notice(provider: str, request: Request) -> dict[str, str]:
        """A provider's notice: check the signature, drop repeats, pass it on."""
        body = await request.body()
        expected = hmac.new(webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, request.headers.get(SIGNATURE_HEADER, "")):
            raise HTTPException(status_code=401, detail="bad signature")
        payload = json.loads(body)
        if not await seen.mark_once(f"notice:{provider}:{payload['key']}"):
            return {"status": "duplicate ignored"}
        reference = payload.get("reference")
        confirmation = {
            "key": payload["key"],
            "approved": payload["approved"],
            "reference": f"{provider}|{reference}" if reference else None,
            "reason": payload.get("reason"),
        }
        response = await payments.post("/internal/confirmations", json=confirmation)
        response.raise_for_status()
        return {"status": "applied"}

    return app


def webhook_secret_from_env() -> str:
    """The secret shared with the providers."""
    return os.environ.get("WEBHOOK_SECRET", "sim-secret")
