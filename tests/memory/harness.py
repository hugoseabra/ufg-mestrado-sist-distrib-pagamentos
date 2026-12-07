"""Wires every service in one process for the memory test level.

The services are the real FastAPI applications; only the transport (in-process
ASGI instead of the network) and the storage adapters (memory instead of
PostgreSQL) differ from the container level.
"""

from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx

from ext_sim.api import create_app as create_ext_sim_app
from ext_sim.bank import Bank
from gateway.api import create_app as create_gateway_app
from ledger.api import create_app as create_ledger_app
from ledger.store import InMemoryLedgerStore
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app as create_payments_app
from payments.orchestrator import PaymentOrchestrator
from paysdk.client import PaymentsClient

TEST_API_KEY = "test-merchant-key"


@dataclass
class Platform:
    """Handles a scenario needs: the client SDK plus the stores it inspects."""

    sdk: PaymentsClient
    gateway: httpx.AsyncClient
    bank: Bank
    ledger_store: InMemoryLedgerStore


def _in_process(app, stack: AsyncExitStack, name: str) -> httpx.AsyncClient:
    """Return an HTTP client that calls ``app`` without leaving the process."""
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://{name}")
    stack.push_async_callback(client.aclose)
    return client


def build_platform(stack: AsyncExitStack) -> Platform:
    """Start every service and connect them the way the deployment does."""
    bank = Bank()
    ext_sim = _in_process(create_ext_sim_app(bank), stack, "ext-sim")

    ledger_store = InMemoryLedgerStore()
    ledger = _in_process(create_ledger_app(ledger_store), stack, "ledger")

    orchestrator = PaymentOrchestrator(
        ledger=HttpLedger(ledger), provider=HttpBankProvider(ext_sim)
    )
    payments = _in_process(create_payments_app(orchestrator), stack, "payments")

    gateway = _in_process(
        create_gateway_app(payments=payments, api_keys={TEST_API_KEY}), stack, "gateway"
    )
    sdk = PaymentsClient(gateway=gateway, vault=ext_sim, api_key=TEST_API_KEY)
    return Platform(sdk=sdk, gateway=gateway, bank=bank, ledger_store=ledger_store)
