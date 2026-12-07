"""HTTP client shared by the services: every call has a deadline."""

import httpx

DEFAULT_TIMEOUT_S = 2.0


def make_client(base_url: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> httpx.AsyncClient:
    """Return a client for ``base_url`` whose calls give up after ``timeout_s``."""
    return httpx.AsyncClient(base_url=base_url, timeout=timeout_s)
