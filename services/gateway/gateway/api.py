"""API gateway: the single entry point of the platform.

It authenticates the merchant, enforces the contract rule that every request
that moves money carries an idempotency key, and forwards the request.
"""

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER


def create_app(payments: httpx.AsyncClient, api_keys: set[str]) -> FastAPI:
    """Build the gateway in front of the payment service."""
    app = FastAPI(title="gateway")

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.api_route("/payments", methods=["POST"])
    @app.api_route("/payments/{path:path}", methods=["GET", "POST"])
    async def forward(request: Request, path: str = "") -> Response:
        """Authenticate, check the contract and forward to the payment service."""
        if request.headers.get(API_KEY_HEADER) not in api_keys:
            return JSONResponse({"detail": "unknown API key"}, status_code=401)
        key = request.headers.get(IDEMPOTENCY_HEADER)
        if request.method == "POST" and not key:
            return JSONResponse({"detail": "Idempotency-Key header is required"}, status_code=400)
        upstream = await payments.request(
            request.method,
            f"/payments/{path}" if path else "/payments",
            content=await request.body(),
            headers={
                "content-type": "application/json",
                **({IDEMPOTENCY_HEADER: key} if key else {}),
            },
        )
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type"),
        )

    return app
