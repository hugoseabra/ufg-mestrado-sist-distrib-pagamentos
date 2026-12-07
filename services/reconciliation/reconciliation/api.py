"""HTTP interface of reconciliation: run a day on demand (the scheduler calls it on AWS)."""

import httpx
from fastapi import FastAPI

from reconciliation.reconciler import Reconciler, ReconciliationReport


class HttpSettlement:
    """The providers' report, through the integration layer."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the integration layer."""
        self._client = client

    async def settlement(self) -> list[dict]:
        """Rows of the settlement report."""
        response = await self._client.get("/provider/settlement")
        response.raise_for_status()
        return response.json()


class HttpResolver:
    """The payment service's resolver of open payments."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the payment service."""
        self._client = client

    async def run_once(self, older_than_s: float = 30.0) -> list:
        """Ask the payment service to settle what is stuck."""
        response = await self._client.post(
            "/internal/resolver/run", params={"older_than_s": older_than_s}
        )
        response.raise_for_status()
        return response.json()


def create_app(reconciler: Reconciler) -> FastAPI:
    """Build the reconciliation application."""
    app = FastAPI(title="reconciliation")

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Answer the container healthcheck."""
        return {"status": "ok"}

    @app.post("/reconciliation/{day}")
    async def run(day: str) -> ReconciliationReport:
        """Close and reconcile ``day``."""
        return await reconciler.run(day)

    return app
