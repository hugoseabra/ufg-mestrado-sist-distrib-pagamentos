"""HTTP interface of the synchronous antifraud."""

import asyncio
import os

from fastapi import FastAPI, Response
from pydantic import BaseModel

from antifraud.rules import FraudCheck, FraudDecision, Rules


class Delay(BaseModel):
    """Test control: answer late, to exercise the caller's failure policy."""

    seconds: float


def create_app(rules: Rules, faults_enabled: bool | None = None) -> FastAPI:
    """Build the antifraud application around one rule engine."""
    if faults_enabled is None:
        faults_enabled = os.environ.get("FAULTS_ENABLED") == "1"
    app = FastAPI(title="antifraud")
    delay = {"seconds": 0.0}

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/check")
    async def check(request: FraudCheck) -> FraudDecision:
        """Approve or decline one authorization."""
        if delay["seconds"]:
            await asyncio.sleep(delay["seconds"])
        return await rules.check(request)

    if faults_enabled:

        @app.post("/control/delay", status_code=204)
        async def set_delay(request: Delay) -> Response:
            """Test control: delay every answer by ``seconds`` (0 to stop)."""
            delay["seconds"] = request.seconds
            return Response(status_code=204)

    return app
