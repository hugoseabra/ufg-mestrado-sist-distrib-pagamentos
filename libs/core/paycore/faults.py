"""Breakpoints: named places where a test can make a service fail on purpose.

A service calls :meth:`Breakpoints.hit` at a step of the journey. Nothing
happens unless a test armed that name. ``crash`` stops the service: in a
container (``FAULTS_EXIT=1``) the process exits at once, as a real crash
would; in the memory level it raises :class:`SimulatedCrash`.
"""

import os
from enum import StrEnum

from pydantic import BaseModel


class SimulatedCrash(Exception):  # noqa: N818 - it is not an error of the domain
    """The service stops here, as if its process had died."""


class BreakpointAction(StrEnum):
    """What happens when an armed breakpoint is reached."""

    CRASH = "crash"


class ArmRequest(BaseModel):
    """Test control: arm one breakpoint for the next ``times`` hits."""

    name: str
    action: BreakpointAction = BreakpointAction.CRASH
    times: int = 1


class Breakpoints:
    """Registry of the breakpoints armed in one service process."""

    def __init__(self, exit_process: bool | None = None) -> None:
        """Start with nothing armed; ``exit_process`` defaults to ``FAULTS_EXIT == "1"``."""
        if exit_process is None:
            exit_process = os.environ.get("FAULTS_EXIT") == "1"
        self._exit_process = exit_process
        self._armed: dict[str, int] = {}

    def arm(self, request: ArmRequest) -> None:
        """Arm ``request.name`` for the next ``request.times`` hits."""
        self._armed[request.name] = request.times

    def arm_name(self, name: str, times: int = 1) -> None:
        """Arm ``name`` to crash on its next ``times`` hits."""
        self.arm(ArmRequest(name=name, times=times))

    def clear(self) -> None:
        """Disarm everything."""
        self._armed.clear()

    def hit(self, name: str, exit_process: bool | None = None) -> None:
        """Fail here if a test armed ``name``; otherwise do nothing."""
        remaining = self._armed.get(name, 0)
        if remaining <= 0:
            return
        self._armed[name] = remaining - 1
        if self._exit_process if exit_process is None else exit_process:
            os._exit(1)
        raise SimulatedCrash(name)
