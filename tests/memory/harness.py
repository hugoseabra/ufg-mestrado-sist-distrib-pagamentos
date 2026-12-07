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
from ext_sim.faults import BankFaults
from gateway.api import create_app as create_gateway_app
from ledger.api import create_app as create_ledger_app
from ledger.store import InMemoryLedgerStore
from paycore.faults import Breakpoints
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app as create_payments_app
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver
from paysdk.client import PaymentsClient

TEST_API_KEY = "test-merchant-key"
BANK_TIMEOUT_S = 0.2


@dataclass
class Platform:
    """Handles a scenario needs: the client SDK plus the stores it inspects."""

    sdk: PaymentsClient
    gateway: httpx.AsyncClient
    bank: Bank
    ledger_store: InMemoryLedgerStore
    bank_faults: BankFaults
    gateway_breakpoints: Breakpoints
    payments_breakpoints: Breakpoints
    orchestrator: PaymentOrchestrator
    resolver: PendingResolver


def _in_process(app, stack: AsyncExitStack, name: str) -> httpx.AsyncClient:
    """Return an HTTP client that calls ``app`` without leaving the process."""
    # A crash inside a service reaches the caller as a 500, as over the network.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    client = httpx.AsyncClient(transport=transport, base_url=f"http://{name}")
    stack.push_async_callback(client.aclose)
    return client


def build_platform(stack: AsyncExitStack) -> Platform:
    """Start every service and connect them the way the deployment does."""
    bank = Bank()
    bank_faults = BankFaults()
    ext_sim = _in_process(
        create_ext_sim_app(bank, faults_enabled=True, faults=bank_faults), stack, "ext-sim"
    )

    ledger_store = InMemoryLedgerStore()
    ledger = _in_process(create_ledger_app(ledger_store), stack, "ledger")

    payments_breakpoints = Breakpoints(exit_process=False)
    orchestrator = PaymentOrchestrator(
        ledger=HttpLedger(ledger),
        provider=HttpBankProvider(ext_sim, timeout_s=BANK_TIMEOUT_S),
        breakpoints=payments_breakpoints,
    )
    resolver = PendingResolver(orchestrator._ledger, orchestrator)
    payments = _in_process(
        create_payments_app(orchestrator, resolver=resolver, faults_enabled=True),
        stack,
        "payments",
    )

    gateway_breakpoints = Breakpoints(exit_process=False)
    gateway = _in_process(
        create_gateway_app(
            payments=payments,
            api_keys={TEST_API_KEY},
            breakpoints=gateway_breakpoints,
            faults_enabled=True,
        ),
        stack,
        "gateway",
    )
    sdk = PaymentsClient(gateway=gateway, vault=ext_sim, api_key=TEST_API_KEY, backoff_s=0.01)
    return Platform(
        sdk=sdk,
        gateway=gateway,
        bank=bank,
        ledger_store=ledger_store,
        bank_faults=bank_faults,
        gateway_breakpoints=gateway_breakpoints,
        payments_breakpoints=payments_breakpoints,
        orchestrator=orchestrator,
        resolver=resolver,
    )
