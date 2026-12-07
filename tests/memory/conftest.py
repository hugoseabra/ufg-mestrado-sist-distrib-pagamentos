"""Fixtures of the memory test level."""

from contextlib import AsyncExitStack

import pytest
from harness import Platform, build_platform


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only."""
    return "asyncio"


@pytest.fixture
async def platform() -> Platform:
    """Provide the whole platform running in this process, torn down after the test."""
    async with AsyncExitStack() as stack:
        yield build_platform(stack)
