"""Wires every service in one process for the memory test level.

The services are the real FastAPI applications; only the transport (in-process
ASGI instead of the network) and the storage adapters (memory instead of
PostgreSQL) differ from the container level.
"""

from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx

from antifraud.api import create_app as create_antifraud_app
from antifraud.rules import Rules
from ext_sim.api import create_app as create_ext_sim_app
from ext_sim.bank import Bank
from ext_sim.faults import BankFaults
from ext_sim.providers import notice_body, sign
from fraud_analytics.signals import VelocitySignals
from gateway.api import create_app as create_gateway_app
from integration.api import create_app as create_integration_app
from integration.providers import ProviderClient
from integration.router import ProviderRouter
from ledger.api import create_app as create_ledger_app
from ledger.store import InMemoryLedgerStore
from notifications.notifier import HttpMailbox, Notifier
from paycore.bus import InMemoryBus
from paycore.consumer import IdempotentConsumer
from paycore.counters import InMemoryCounters
from paycore.events import TOPIC_PAYMENTS, TOPIC_RETRY
from paycore.faults import Breakpoints
from paycore.locks import InMemoryLocks
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app as create_payments_app
from payments.fraud import HttpFraud
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver
from paysdk.client import PaymentsClient
from publisher.relay import Relay
from read_views.projector import InMemoryViews, Projector

TEST_API_KEY = "test-merchant-key"
BANK_TIMEOUT_S = 0.2
FRAUD_VELOCITY_LIMIT = 5
FAIL_OPEN_MAX_CENTS = 10_000
WEBHOOK_SECRET = "test-secret"


class _Late:
    """A client wired after construction (payments and integration call each other)."""

    client: httpx.AsyncClient | None = None

    def __getattr__(self, name: str):
        return getattr(self.client, name)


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
    bus: InMemoryBus
    counters: InMemoryCounters
    relay: Relay
    consumers: dict[str, IdempotentConsumer]
    projector: Projector
    antifraud: httpx.AsyncClient
    integration: httpx.AsyncClient
    router: ProviderRouter
    payments: httpx.AsyncClient
    locks: InMemoryLocks

    async def drain(self) -> None:
        """Publish the outbox and let every consumer catch up (retries included)."""
        for _ in range(10):
            await self.relay.drain()
            for consumer in self.consumers.values():
                await consumer.drain()
            if not await self.ledger_store.pending_events():
                return


def _in_process(app, stack: AsyncExitStack, name: str) -> httpx.AsyncClient:
    """Return an HTTP client that calls ``app`` without leaving the process."""
    # A crash inside a service reaches the caller as a 500, as over the network.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    client = httpx.AsyncClient(transport=transport, base_url=f"http://{name}")
    stack.push_async_callback(client.aclose)
    return client


def build_platform(stack: AsyncExitStack, region: str = "a") -> Platform:
    """Start every service and connect them the way the deployment does."""
    bank = Bank()
    bank_faults = BankFaults()
    wiring: dict[str, httpx.AsyncClient] = {}

    async def webhook(provider: str, key: str, result, amount_cents: int) -> None:
        """The provider's signed notice, delivered to the integration layer in process."""
        body = notice_body(key, result, amount_cents)
        await wiring["integration"].post(
            f"/webhooks/{provider}",
            content=body,
            headers={"X-Signature": sign(WEBHOOK_SECRET, body)},
        )

    ext_sim = _in_process(
        create_ext_sim_app(bank, faults_enabled=True, faults=bank_faults, webhook=webhook),
        stack,
        "ext-sim",
    )

    ledger_store = InMemoryLedgerStore()
    ledger = _in_process(create_ledger_app(ledger_store), stack, "ledger")

    counters = InMemoryCounters()
    antifraud = _in_process(
        create_antifraud_app(
            Rules(counters, velocity_limit=FRAUD_VELOCITY_LIMIT), faults_enabled=True
        ),
        stack,
        "antifraud",
    )

    locks = InMemoryLocks()
    wiring_proxy = _Late()
    payments_breakpoints = Breakpoints(exit_process=False)
    orchestrator = PaymentOrchestrator(
        locks=locks,
        ledger=HttpLedger(ledger),
        provider=HttpBankProvider(
            wiring_proxy := _Late(), timeout_s=BANK_TIMEOUT_S, prefix="/provider"
        ),
        breakpoints=payments_breakpoints,
        fraud=HttpFraud(antifraud, timeout_s=0.1, fail_open_max_cents=FAIL_OPEN_MAX_CENTS),
    )
    orchestrator.region = region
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

    router = ProviderRouter(
        {
            name: ProviderClient(name, kind, ext_sim, timeout_s=BANK_TIMEOUT_S)
            for name, kind in [
                ("bank", "card"),
                ("backup", "card"),
                ("transfer", "transfer"),
                ("transfer-backup", "transfer"),
            ]
        },
        breaker_threshold=3,
        breaker_open_s=0.3,
    )
    integration = _in_process(
        create_integration_app(router, ext_sim, payments, counters, WEBHOOK_SECRET),
        stack,
        "integration",
    )
    wiring["integration"] = integration
    wiring_proxy.client = integration

    bus = InMemoryBus()
    relay = Relay(ledger_store, bus, Breakpoints(exit_process=False))
    projector = Projector(InMemoryViews())
    handlers = {
        "notifications": Notifier(HttpMailbox(ext_sim)).handle,
        "read_views": projector.handle,
        "fraud_analytics": VelocitySignals(
            counters, bus, limit=FRAUD_VELOCITY_LIMIT, window_s=3600
        ).handle,
    }
    consumers = {
        group: IdempotentConsumer(
            group, bus.consumer(group, TOPIC_PAYMENTS, TOPIC_RETRY), bus, counters, handler
        )
        for group, handler in handlers.items()
    }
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
        bus=bus,
        counters=counters,
        relay=relay,
        consumers=consumers,
        projector=projector,
        antifraud=antifraud,
        locks=locks,
        integration=integration,
        router=router,
        payments=payments,
    )
