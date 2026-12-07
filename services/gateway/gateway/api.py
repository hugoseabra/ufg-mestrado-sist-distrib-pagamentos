"""API gateway: the single entry point of the platform.

It authenticates the merchant, enforces the contract rule that every request
that moves money carries an idempotency key, and forwards the request.
"""

import os

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from paycore.contracts import API_KEY_HEADER, IDEMPOTENCY_HEADER
from paycore.faults import ArmRequest, Breakpoints, SimulatedCrash

DROP_REPLY = "gateway.drop_reply"


def create_app(
    payments: httpx.AsyncClient,
    api_keys: set[str],
    breakpoints: Breakpoints | None = None,
    faults_enabled: bool | None = None,
) -> FastAPI:
    """Build the gateway in front of the payment service.

    With ``faults_enabled`` (default: ``FAULTS_ENABLED=1``) a test can arm
    ``gateway.drop_reply``: the request is executed but its reply is lost (504).
    """
    if faults_enabled is None:
        faults_enabled = os.environ.get("FAULTS_ENABLED") == "1"
    breakpoints = breakpoints or Breakpoints(exit_process=False)
    app = FastAPI(title="gateway")

    if faults_enabled:

        @app.post("/internal/faults", status_code=204)
        async def arm(request: ArmRequest) -> Response:
            """Test control: arm a breakpoint of the gateway."""
            breakpoints.arm(request)
            return Response(status_code=204)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.api_route("/quotes", methods=["POST"])
    @app.api_route("/payouts", methods=["POST"])
    @app.api_route("/payments", methods=["POST"])
    @app.api_route("/payments/{path:path}", methods=["GET", "POST"])
    async def forward(request: Request, path: str = "") -> Response:
        """Authenticate, check the contract and forward to the payment service."""
        if request.headers.get(API_KEY_HEADER) not in api_keys:
            return JSONResponse({"detail": "unknown API key"}, status_code=401)
        key = request.headers.get(IDEMPOTENCY_HEADER)
        moves_money = request.method == "POST" and request.url.path != "/quotes"
        if moves_money and not key:
            return JSONResponse({"detail": "Idempotency-Key header is required"}, status_code=400)
        try:
            upstream = await payments.request(
                request.method,
                request.url.path,
                content=await request.body(),
                headers={
                    "content-type": "application/json",
                    **({IDEMPOTENCY_HEADER: key} if key else {}),
                },
            )
        except httpx.TransportError as error:
            # The replica died or never answered: the client must resend with the same key.
            return JSONResponse({"detail": f"payments unreachable: {error!r}"}, status_code=502)
        try:
            breakpoints.hit(DROP_REPLY, exit_process=False)
        except SimulatedCrash:
            return JSONResponse({"detail": "reply lost on the way back"}, status_code=504)
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type"),
        )

    return app
