"""Circuit breaker per provider (D14).

Closed: calls pass. After ``threshold`` failures in a row it opens and calls
are not even tried, so a provider that is down costs nothing. After
``open_s`` it lets one call through (half open): success closes it, failure
opens it again.
"""

import time
from enum import StrEnum


class BreakerState(StrEnum):
    """Where the breaker is."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """One provider's breaker."""

    def __init__(self, threshold: int = 3, open_s: float = 5.0) -> None:
        """Open after ``threshold`` failures in a row; try again after ``open_s``."""
        self._threshold = threshold
        self._open_s = open_s
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> BreakerState:
        """Current state."""
        if self._opened_at is None:
            return BreakerState.CLOSED
        if time.monotonic() - self._opened_at >= self._open_s:
            return BreakerState.HALF_OPEN
        return BreakerState.OPEN

    def allow(self) -> bool:
        """Whether a call may be tried now."""
        return self.state is not BreakerState.OPEN

    def success(self) -> None:
        """A call worked: close."""
        self._failures = 0
        self._opened_at = None

    def failure(self) -> None:
        """A call failed: count it; open past the threshold (or again, if half open)."""
        self._failures += 1
        if self.state is BreakerState.HALF_OPEN or self._failures >= self._threshold:
            self._opened_at = time.monotonic()
