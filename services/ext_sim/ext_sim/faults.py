"""Failures the tests program into the simulated bank.

Modes, per operation (``authorize`` or ``capture``):

- ``delay``: wait, then answer normally.
- ``lose_reply``: do the operation, then hold the answer (the caller times out).
- ``drop``: do nothing and hold the answer (the request never arrived).
"""

import asyncio
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel


class FaultMode(StrEnum):
    """How the bank misbehaves for one operation."""

    DELAY = "delay"
    LOSE_REPLY = "lose_reply"
    DROP = "drop"


class FaultRequest(BaseModel):
    """Test control: program a failure for one operation."""

    operation: str
    mode: FaultMode
    seconds: float = 5.0
    times: int = 1
    match: str | None = None


@dataclass
class _Armed:
    """A programmed failure and how many more requests it affects."""

    mode: FaultMode
    seconds: float
    remaining: int
    match: str | None = None


class BankFaults:
    """The failures currently programmed, consumed one request at a time."""

    def __init__(self) -> None:
        """Start with no failure programmed."""
        self._armed: dict[str, _Armed] = {}

    def arm(self, request: FaultRequest) -> None:
        """Program ``request.mode`` for the next ``request.times`` calls of one operation."""
        self._armed[request.operation] = _Armed(
            request.mode, request.seconds, request.times, request.match
        )

    def arm_mode(
        self,
        operation: str,
        mode: str,
        seconds: float = 5.0,
        times: int = 1,
        match: str | None = None,
    ) -> None:
        """Program ``mode`` for the next ``times`` calls of ``operation`` (matching ``match``)."""
        self.arm(
            FaultRequest(
                operation=operation, mode=FaultMode(mode), seconds=seconds, times=times, match=match
            )
        )

    def clear(self) -> None:
        """Remove every programmed failure."""
        self._armed.clear()

    def take(self, operation: str, subject: str = "") -> _Armed | None:
        """Consume the failure programmed for ``operation``, if any.

        A failure armed with ``match`` only hits requests whose ``subject``
        contains it (for example one payment's messages).
        """
        armed = self._armed.get(operation)
        if armed is None or (armed.match is not None and armed.match not in subject):
            return None
        armed.remaining -= 1
        if armed.remaining <= 0:
            del self._armed[operation]
        return armed

    @staticmethod
    async def hold(seconds: float) -> None:
        """Keep the caller waiting."""
        await asyncio.sleep(seconds)
