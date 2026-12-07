"""Synchronous antifraud: rules checked before the bank is called (D3).

Maximum amount, velocity per card (the counters kept by the deep analysis)
and a block list. It answers fast or not at all; what happens when it does
not answer in time is the payment service's failure policy.
"""

from pydantic import BaseModel

from paycore.counters import CounterPort, velocity_key


class FraudCheck(BaseModel):
    """What the antifraud looks at."""

    card_token: str
    merchant_id: str
    amount_cents: int


class FraudDecision(BaseModel):
    """Approve or decline, with the rule that decided."""

    approved: bool
    reason: str | None = None


class Rules:
    """The rule engine."""

    def __init__(
        self,
        counters: CounterPort,
        max_amount_cents: int = 500_000,
        velocity_limit: int = 5,
        blocklist: frozenset[str] = frozenset(),
    ) -> None:
        """Configure the rules."""
        self._counters = counters
        self._max_amount_cents = max_amount_cents
        self._velocity_limit = velocity_limit
        self._blocklist = blocklist

    async def check(self, request: FraudCheck) -> FraudDecision:
        """Apply the rules in order; the first that fails decides."""
        if request.card_token in self._blocklist or request.merchant_id in self._blocklist:
            return FraudDecision(approved=False, reason="blocklisted")
        if request.amount_cents > self._max_amount_cents:
            return FraudDecision(approved=False, reason="amount_above_limit")
        if await self._counters.get(velocity_key(request.card_token)) >= self._velocity_limit:
            return FraudDecision(approved=False, reason="velocity")
        return FraudDecision(approved=True)
