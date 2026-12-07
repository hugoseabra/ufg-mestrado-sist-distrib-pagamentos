"""Bridge between regions (D9, D15).

Consumes the transfers this region sends to others and delivers each one to
the destination region's payment service, with the same key. If the other
region refuses, the sender is compensated here. If the other region cannot
be reached (a partition between regions), the message is not consumed: it
waits in the persistent queue and goes when the network returns.
"""

import httpx

from paycore.consumer import RetryLaterError
from paycore.events import InterregionTransfer


class RegionBridge:
    """Delivers inter-region transfers."""

    def __init__(self, home: httpx.AsyncClient, regions: dict[str, httpx.AsyncClient]) -> None:
        """``home`` is this region's payment service; ``regions`` the others', by name."""
        self._home = home
        self._regions = regions
        self.delivered = 0
        self.compensated = 0

    async def handle(self, event: dict) -> None:
        """Deliver one transfer, compensate a refusal, or wait if the other side is cut off."""
        transfer = InterregionTransfer.model_validate(event)
        body = transfer.model_dump(mode="json")
        try:
            response = await self._regions[transfer.to_region].post(
                "/internal/interregion/receive", json=body
            )
        except httpx.TransportError as error:
            raise RetryLaterError(f"region {transfer.to_region} unreachable") from error
        if response.status_code == 409:
            compensation = await self._home.post("/internal/interregion/compensate", json=body)
            compensation.raise_for_status()
            self.compensated += 1
            return
        if response.status_code >= 500:
            raise RetryLaterError(f"region {transfer.to_region} answered {response.status_code}")
        response.raise_for_status()
        self.delivered += 1
