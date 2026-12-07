"""Provider router (D14): which provider serves a payment, with a reserve.

The rule (payment method -> ordered providers) is configuration, separate
from the code. A provider that is unavailable, or whose breaker is open, is
skipped and the next one is tried. A provider that took the request and did
not answer in time is never replaced: the money may have moved there.

References carry the provider: ``"bank|hold_123"``, so every later step
(capture, release, refund, status) goes back to the provider that holds it.
"""

import httpx

from integration.breaker import CircuitBreaker
from integration.providers import ProviderClient, ProviderUnavailableError
from paycore.contracts import ProviderResult

SEPARATOR = "|"

DEFAULT_ROUTES = {"card": ["bank", "backup"], "transfer": ["transfer", "transfer-backup"]}


class AllProvidersDownError(Exception):
    """Every provider of the route is down or has its breaker open."""


def split(reference: str) -> tuple[str, str]:
    """``"bank|hold_1"`` -> ``("bank", "hold_1")``."""
    provider, _, raw = reference.partition(SEPARATOR)
    return provider, raw


class ProviderRouter:
    """Routes each operation to a provider, with breakers and reserves."""

    def __init__(
        self,
        providers: dict[str, ProviderClient],
        routes: dict[str, list[str]] | None = None,
        breaker_threshold: int = 3,
        breaker_open_s: float = 5.0,
    ) -> None:
        """Keep the adapters, the routing rule and one breaker per provider."""
        self.providers = providers
        self.routes = routes or DEFAULT_ROUTES
        self.breakers = {
            name: CircuitBreaker(breaker_threshold, breaker_open_s) for name in providers
        }
        self.served_by: dict[str, str] = {}

    async def authorize(
        self, method: str, key: str, card_token: str, amount_cents: int
    ) -> ProviderResult:
        """Authorize at the first provider of the route that is up."""
        for name in self.routes[method]:
            breaker = self.breakers[name]
            if not breaker.allow():
                continue
            try:
                result = await self.providers[name].authorize(key, card_token, amount_cents)
            except ProviderUnavailableError:
                breaker.failure()
                continue
            breaker.success()
            self.served_by[key] = name
            if result.reference:
                result.reference = f"{name}{SEPARATOR}{result.reference}"
            return result
        raise AllProvidersDownError(method)

    async def _at(self, reference: str):
        provider, raw = split(reference)
        client = self.providers[provider]
        breaker = self.breakers[provider]
        return client, breaker, raw, provider

    async def capture(self, key: str, reference: str, amount_cents: int) -> ProviderResult:
        """Capture at the provider that holds ``reference``."""
        client, breaker, raw, provider = await self._at(reference)
        result = await self._guarded(breaker, client.capture(key, raw, amount_cents))
        return self._tag(result, provider)

    async def release(self, key: str, reference: str) -> ProviderResult:
        """Release at the provider that holds ``reference``."""
        client, breaker, raw, provider = await self._at(reference)
        return self._tag(await self._guarded(breaker, client.release(key, raw)), provider)

    async def refund(self, key: str, reference: str, amount_cents: int) -> ProviderResult:
        """Refund at the provider that holds ``reference``."""
        client, breaker, raw, provider = await self._at(reference)
        result = await self._guarded(breaker, client.refund(key, raw, amount_cents))
        return self._tag(result, provider)

    async def hold_status(self, reference: str) -> str:
        """Status of the hold at its provider."""
        client, breaker, raw, _ = await self._at(reference)
        return await self._guarded(breaker, client.hold_status(raw))

    async def lookup(self, key: str) -> ProviderResult | None:
        """Ask every provider what ``key`` produced (the first that knows answers)."""
        names = [self.served_by[key]] if key in self.served_by else list(self.providers)
        unreachable = False
        for name in names:
            try:
                result = await self.providers[name].lookup(key)
            except (ProviderUnavailableError, httpx.HTTPError):
                unreachable = True
                continue
            if result is not None:
                if result.reference and SEPARATOR not in result.reference:
                    result.reference = f"{name}{SEPARATOR}{result.reference}"
                return result
        if unreachable:
            raise httpx.ReadTimeout("a provider could not be asked")
        return None

    @staticmethod
    async def _guarded(breaker: CircuitBreaker, call):
        try:
            result = await call
        except ProviderUnavailableError:
            breaker.failure()
            raise
        breaker.success()
        return result

    @staticmethod
    def _tag(result: ProviderResult, provider: str) -> ProviderResult:
        if result.reference and SEPARATOR not in result.reference:
            result.reference = f"{provider}{SEPARATOR}{result.reference}"
        return result
