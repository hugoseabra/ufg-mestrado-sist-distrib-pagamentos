"""Connection settings and handles of the container level."""

import os
from dataclasses import dataclass

import httpx

from paysdk.client import PaymentsClient

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080")
BANK_URL = os.environ.get("BANK_URL", "http://localhost:8090")
LEDGER_DSN = os.environ.get(
    "SCENARIO_LEDGER_DSN", "postgresql://postgres:postgres@localhost:55433/ledger"
)
API_KEY = os.environ.get("SCENARIO_API_KEY", "test-merchant-key")


@dataclass
class Stack:
    """Handles a container scenario needs."""

    sdk: PaymentsClient
    gateway: httpx.AsyncClient
    bank: httpx.AsyncClient
    ledger_dsn: str
